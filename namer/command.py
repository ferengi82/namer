"""
Tools for working with files and directories in namer.
"""

import argparse
import contextlib
import gzip
import os
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from platform import system
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import jsonpickle
from loguru import logger

from namer.comparison_results import ComparisonResults, LookedUpFileInfo, SceneType
from namer.configuration import NamerConfig
from namer.configuration_utils import default_config
from namer.ffmpeg import FFProbeResults, part_of
from namer.fileinfo import FileInfo, parse_file_name
from namer.unfinished import writing
from namer.videophash import PerceptualHash

# what rsync writes to until a file is complete: '.movie.mp4.a1B2c3'
RSYNC_PART = re.compile(r'\.(.+)\.[A-Za-z0-9]{6}')
SAMPLE = re.compile(r'(?<![a-z0-9])sample(?![a-z0-9])', re.IGNORECASE)


# noinspection PyDataclass
@dataclass(init=False, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class Command:
    input_file: Path
    """
    This is the original user/machine input of a target path.
    If this path is a directory a movie is found within it (recursively).
    If this file is a the movie file itself, the parent directory is calculated.
    """
    target_movie_file: Path
    """
    The movie file this name is targeting.
    """
    target_directory: Optional[Path] = None
    """
    The containing directory of a File.  This may be the immediate parent directory, or higher up, depending
    on whether a directory was selected as the input to a naming process.
    """
    parsed_dir_name: bool
    """
    Was the input file a directory and is parsing directory names configured?
    """
    parsed_file: Optional[FileInfo] = None
    """
    The parsed file name.
    """

    inplace: bool = False
    """
    Was the command told to keep the files in place.
    """

    write_from_nfos: bool = False
    """
    Should .nfo files be used as a source of metadata and writen into file tag info and used for naming.
    """

    tpdb_id: Optional[str] = None
    """
    The _id used to identify video in tpdb
    """

    is_auto: bool = True
    """
    If False then it means command was from web ui
    """

    retried: bool = False
    """
    Back from the failed dir, new movies are processed first
    """

    kept_existing: bool = False
    """
    Set by move_to_final_location when a better file of the scene was already in place and the new one was deleted
    """

    config: NamerConfig

    def get_command_target(self):
        return str(self.target_movie_file.resolve())


def free_path(path: Path) -> Path:
    """
    path itself if nothing is there yet, else the first free 'name (n).ext' (a directory: 'name (n)') beside it.
    shutil.move replaces a file of the same name and moves into a directory of the same name.
    """
    if not path.exists() and not path.is_symlink():
        return path

    stem, suffix = (path.name, '') if path.is_dir() else (path.stem, path.suffix)
    number = 1
    while True:
        candidate = path.with_name(f'{stem} ({number}){suffix}')
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        number += 1


def copy_whole(source, target, **kwargs) -> str:
    """
    shutil.copy2, but target appears only once it is complete: namer may be killed meanwhile (docker stop), and half a
    movie under its final name could win against the whole one as its duplicate.
    """
    target = Path(target)
    part = part_of(target)
    try:
        with writing(part):
            shutil.copy2(source, part, **kwargs)
            part.replace(target)
    except BaseException:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
        raise

    return str(target)


def move_file(source: Path, target: Path):
    """
    Moves a file or a directory. shutil.move between file systems is a copy: when that fails (disk full, share gone)
    its half written target is removed, it would pass for the movie later. The source is still there then.
    """
    existed = target.exists()
    try:
        shutil.move(source, target, copy_function=copy_whole)
    except OSError:
        if not existed and _is_copy_of_existing(source, target):
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            else:
                target.unlink()
        raise


def _is_copy_of_existing(source: Path, target: Path) -> bool:
    """
    Whether source still has everything target has. It has not if the copy was done, and deleting source failed half
    way: target is the only complete one then.
    """
    if source.is_dir() and target.is_dir():
        return all(os.path.lexists(source / entry.relative_to(target)) for entry in target.rglob('*'))

    return source.is_file() and target.is_file()


def move_command_files(target: Optional[Command], new_target: Path, is_auto: bool = True) -> Optional[Command]:
    if not target:
        return None

    # Never over an entry of the same name: two scenes may share a name (parts of a series with one title and date),
    # and the work dir may hold the one still being processed (2026-12-06: five of six such copies were replaced that way)
    if target.target_directory and target.input_file == target.target_directory:
        working_dir = free_path(Path(new_target) / target.target_directory.name)
        logger.info('Moving {} to {} for processing', target.target_directory, working_dir)
        move_file(target.target_directory, working_dir)
        output = make_command(working_dir, target.config, is_auto=is_auto)
    else:
        working_file = free_path(Path(new_target) / target.target_movie_file.name)
        move_file(target.target_movie_file, working_file)
        logger.info('Moving {} to {} for processing', target.target_movie_file, working_file)
        output = make_command(working_file, target.config, is_auto=is_auto)

    if output:
        output.tpdb_id = target.tpdb_id
        output.inplace = target.inplace
        output.write_from_nfos = target.write_from_nfos

    return output


def write_log_file(movie_file: Optional[Path], match_attempts: Optional[ComparisonResults], namer_config: NamerConfig) -> Optional[Path]:
    """
    Given porndb scene results sorted by how closely they match a file,  write the contents
    of the result matches to a log file with json pickle, the ui could reconstitute the results
    """
    log_name = None
    if movie_file:
        log_name = movie_file.with_name(movie_file.stem + '_namer.json.gz')
        logger.info('Writing log to {}', log_name)
        if match_attempts:
            for result in match_attempts.results:
                del result.looked_up.original_query
                del result.looked_up.original_response

        json_out = jsonpickle.encode(match_attempts, separators=(',', ':'), keys=False)
        try:
            log_name.write_bytes(gzip.compress(json_out.encode('UTF-8')) if json_out else b'')
        except OSError as error:
            # the movie is in its place already, posters and the rest still have to follow
            logger.error('Could not write the log {}: {}', log_name, error)
            with contextlib.suppress(OSError):
                log_name.unlink(missing_ok=True)
            return None

        set_permissions(log_name, namer_config)

    return log_name


def _set_perms(target: Path, config: NamerConfig):
    file_perm: Optional[int] = int(str(config.set_file_permissions), 8) if config.set_file_permissions else None
    dir_perm: Optional[int] = int(str(config.set_dir_permissions), 8) if config.set_dir_permissions else None

    if config.set_gid or config.set_uid:
        os.lchown(target, uid=config.set_uid if config.set_uid else -1, gid=config.set_gid if config.set_gid else -1)

    if target.is_dir() and dir_perm:
        target.chmod(dir_perm)
    elif target.is_file() and file_perm:
        target.chmod(file_perm)


def set_permissions(file: Optional[Path], config: NamerConfig, recursive: bool = True):
    """
    Given a file or dir, set permissions from NamerConfig.set_file_permissions,
    NamerConfig.set_dir_permissions, and uid/gid if set for the current process, recursively if asked.
    """
    if system() != 'Windows' and file and file.exists() and config.update_permissions_ownership:
        _set_perms(file, config)
        if recursive and file.is_dir():
            for target in file.rglob('**/*'):
                _set_perms(target, config)


def extract_relevant_attributes(ffprobe_results: Optional[FFProbeResults], config: NamerConfig) -> Tuple[float, int, int]:
    if not ffprobe_results:
        return 0, 0, 0

    stream = ffprobe_results.get_default_video_stream()
    if not stream:
        return 0, 0, 0

    # mkv, webm and others give no duration per stream, only for the whole file
    duration = stream.duration if stream.duration and stream.duration > 0 else ffprobe_results.get_format().duration
    return duration, stream.height if stream.height else 0, get_codec_value(stream.codec_name.lower(), config)


# Two encodes of one scene differ in duration by fractions of a second: within this, resolution and codec decide
DURATION_TOLERANCE_SECONDS = 2.0

# Bits of 64 between the phashes of two movies from which on they are no copies: unrelated ones differ in some 32
OTHER_PICTURES = 16

# A copy of the same codec and resolution is better if it is larger by more than this
LARGER = 1.1


def better_movie(current: Tuple[float, int, int], selected: Tuple[float, int, int]) -> bool:
    """
    True if current is the better of two copies: clearly longer (the other one is cut off), else the higher
    resolution, else the more desired codec. Comparing durations exactly made a 1080p copy a few milliseconds longer
    win over a 2160p one, and the 2160p one was deleted.
    """
    if abs(current[0] - selected[0]) > DURATION_TOLERANCE_SECONDS:
        return current[0] > selected[0]

    return greater_than(current[1:], selected[1:])


def get_codec_value(codec: str, config: NamerConfig) -> int:
    desired_codecs = list(config.desired_codec)
    desired_codecs.reverse()
    if codec in desired_codecs:
        return desired_codecs.index(codec) + 1

    return 0


def greater_than(seq1: Sequence, seq2: Sequence) -> bool:
    for val in zip(seq1, seq2):
        if val[0] > val[1]:
            return True

        if val[0] == val[1]:
            continue
        else:
            return False

    return False  # equal


def selected_best_movie(movies: List[str], config: NamerConfig) -> Optional[Path]:
    """
    The copy to keep, the others get deleted. Those above max_desired_resolutions only count if there is no other one
    that is readable and as long: a damaged or cut off copy must not replace a whole movie for being small enough.
    """
    if not movies:
        return None

    copies = [(Path(movie), extract_relevant_attributes(config.ffmpeg.ffprobe(Path(movie)), config)) for movie in movies]
    if config.max_desired_resolutions != -1:
        longest = max(values[0] for _, values in copies)
        fitting = [copy for copy in copies if 0 < copy[1][1] <= config.max_desired_resolutions and copy[1][0] >= longest - DURATION_TOLERANCE_SECONDS]
        copies = fitting or copies

    selected, selected_values = copies[0]
    for current, current_values in copies[1:]:
        if better_movie(current_values, selected_values):
            selected, selected_values = current, current_values

    as_long = [movie for movie, values in copies if abs(values[0] - selected_values[0]) <= DURATION_TOLERANCE_SECONDS]
    return _larger_of_the_same_kind(selected, as_long, config)


def _larger_of_the_same_kind(selected: Path, copies: List[Path], config: NamerConfig) -> Path:
    """
    Same codec, resolution and runtime: the clearly larger copy has the better pictures. Tags and posters make some
    difference in size too, then the selected one stays.
    """

    def kind(movie: Path) -> Optional[Tuple[str, int, int]]:
        probe = config.ffmpeg.ffprobe(movie)
        stream = probe.get_default_video_stream() if probe else None
        return (stream.codec_name.lower(), stream.width or 0, stream.height or 0) if stream else None

    wanted = kind(selected)
    same = [movie for movie in copies if wanted and kind(movie) == wanted]
    if len(same) < 2:
        return selected

    largest = max(same, key=lambda movie: movie.stat().st_size)
    size, largest_size = selected.stat().st_size, largest.stat().st_size
    if largest_size <= size * LARGER:
        return selected

    logger.info('Of two copies of the same kind the larger one is kept, {} instead of {} MB: {}', largest_size // 1_000_000, size // 1_000_000, largest)
    return largest


def _other_pictures(movie: str, phash: Optional[PerceptualHash], config: NamerConfig, unknown: bool = False) -> bool:
    """
    Whether the movie shows something else than the phash, two encodes of a scene differ by some bits of 64 only.
    unknown is the answer if the movie has no phash.
    """
    if not phash:
        return False

    from namer.namer import calculate_phash  # it imports this module

    other = calculate_phash(Path(movie), config)
    return other.phash - phash.phash > OTHER_PICTURES if other else unknown


def _copies_of(new: str, movies: List[str], config: NamerConfig, phash: Optional[PerceptualHash] = None, unlabelled: Sequence[str] = ()) -> List[str]:
    """
    The movies of the same name that are copies of the new one (itself included), told by the runtime and, as the others
    get deleted, by the phash of the new one if it is known. The others are
    other scenes: ThePornDB has many that share site, date and title (the parts of a movie). The longest one was kept,
    all others deleted as if they were cut off. The same for those that cannot be read: nothing is known about them.
    Those of unlabelled may well be another scene of that title: no copy without a phash.
    """

    def runtime(movie: str) -> float:
        return extract_relevant_attributes(config.ffmpeg.ffprobe(Path(movie)), config)[0]

    if len(movies) < 2:
        return movies

    wanted = runtime(new)
    copies = []
    for movie in movies:
        seconds = wanted if movie == new else runtime(movie)
        if movie == new or (wanted and seconds and abs(seconds - wanted) <= DURATION_TOLERANCE_SECONDS):
            if movie != new and _other_pictures(movie, phash, config, movie in unlabelled):
                logger.info('Kept beside {}, not a copy of it: other pictures: {}', new, movie)
            else:
                copies.append(movie)
        else:
            logger.info('Kept beside {}, not a copy of it: {:.0f} and {:.0f} seconds: {}', new, wanted, seconds, movie)

    return copies


def _unlabelled(metadata: LookedUpFileInfo, name_template: str, target_dir: Path, config: NamerConfig) -> List[str]:
    """
    The movies that have the name of this one without its scene_label.
    """
    plain = copy(metadata)
    plain.scene_label = None
    found: List[str] = []
    while True:
        movie = (target_dir / plain.new_file_name(name_template, config, f'({len(found)})')).resolve()
        if not movie.exists() or str(movie) in found:
            return found

        found.append(str(movie))


def move_to_final_location(command: Command, new_metadata: LookedUpFileInfo) -> Command:
    """
    Moves a file or directory to its final location after verifying there is no collision.
    Should a collision occur, the file is appropriately renamed to avoid collision.
    """

    # determine where we will move the movie, and how we will name it.
    # if in_place is False we will move it to the config defined destination dir.
    # if a directory name was passed in we will rename the dir with the relative_path_name from the config
    # else we will just rename the movie in its current location (as all that was defined in the command was the movie file.)
    name_template = get_inplace_name_template_by_type(command.config, new_metadata.type)

    target_dir = command.target_movie_file.parent
    if command.target_directory:
        name_template = get_new_relative_path_name_template_by_type(command.config, new_metadata.type)
        target_dir = command.target_directory.parent

    if not command.inplace:
        name_template = get_new_relative_path_name_template_by_type(command.config, new_metadata.type)
        target_dir = command.config.dest_dir

    infix = 0
    # Find non-conflicting movie name.
    movies: List[str] = []
    while True:
        relative_path = Path(new_metadata.new_file_name(name_template, command.config, f'({infix})'))
        movie_name = target_dir / relative_path
        movie_name = movie_name.resolve()
        infix += 1
        if not movie_name.exists():
            break

        movies.append(str(movie_name))
        if command.target_movie_file.samefile(movie_name):
            break

    # Create the new dir if needed and move the movie file to it.
    new_dirs = [directory for directory in movie_name.parents if not directory.exists()]
    movie_name.parent.mkdir(exist_ok=True, parents=True)
    move_file(command.target_movie_file, movie_name)
    new_location = movie_name
    if str(movie_name) not in movies:
        # renamed in place and named right already: listed twice, it was deleted as the duplicate of itself
        movies.append(str(movie_name))
    kept_existing = False

    # Now that all files are in place we'll see if we intend to minimize duplicates
    if not command.config.preserve_duplicates:
        unlabelled: List[str] = []
        if new_metadata.scene_label and command.parsed_file and command.parsed_file.hashes:
            # a copy from before the scenes of this title were labelled: the pictures have to tell, not the runtime alone
            unlabelled = _unlabelled(new_metadata, name_template, target_dir, command.config)
            movies += unlabelled

        movies = _copies_of(str(movie_name), movies, command.config, command.parsed_file.hashes if command.parsed_file else None, unlabelled)

    if not command.config.preserve_duplicates and len(movies) > 1:
        # the best one gets the first name any of the copies has
        final_location = Path(movies[0])
        selected_movie = selected_best_movie(movies, command.config)
        if selected_movie:
            movies.remove(str(selected_movie))
            if str(selected_movie.resolve()) != str(final_location.resolve()):
                movies.remove(str(final_location))
                final_location.unlink()
                move_file(selected_movie, final_location)
                movie_name = final_location

            for movie in movies:
                Path(movie).unlink()

            # The best one now sits at final_location. When that is a file that was there before, the file just
            # moved in is gone: name the survivor, never the deleted one (tagging it raised FileNotFoundError)
            movie_name = final_location
            kept_existing = str(selected_movie.resolve()) != str(new_location.resolve())

    containing_dir: Optional[Path] = None
    if relative_path.parts:
        containing_dir = target_dir / relative_path.parent

    moved_files: List[Path] = []
    # we want to retain files if asked and if a directory will exist.
    if command.target_directory and not command.config.del_other_files and containing_dir:
        containing_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f'moving other files to new dir: {containing_dir} from {command.target_directory}')
        # first remove namer log if exists
        possible_log = command.target_movie_file.parent / (command.target_movie_file.stem + '_namer.json.gz')
        if possible_log.exists():
            possible_log.unlink()

        # move directory contents
        for file in list(command.target_directory.iterdir()):
            dest_file = containing_dir / file.name
            if file != command.target_movie_file and not (dest_file.exists() and dest_file.samefile(file)):
                # several scenes may share the directory: a cover.jpg must not replace the one of another scene
                dest_file = free_path(dest_file)
                move_file(file, dest_file)
                moved_files.append(dest_file)

    # Only for what came in and what was created for it: the directory may hold all movies of a studio
    if containing_dir and containing_dir.resolve() != target_dir.resolve():
        new_dirs.append(containing_dir)
    for directory in new_dirs:
        set_permissions(directory, command.config, recursive=False)
    for file in (movie_name, *moved_files):
        set_permissions(file, command.config)

    output = Command()
    output.kept_existing = kept_existing
    if movie_name:
        output.target_movie_file = movie_name
        output.input_file = movie_name

    if containing_dir:
        output.target_directory = containing_dir
        output.input_file = containing_dir

    if command.target_directory and not is_relative_to(output.target_directory, command.target_directory):
        shutil.rmtree(command.target_directory)

    return output


def is_relative_to(potential_sub: Optional[Path], potential_parent: Optional[Path]) -> bool:
    try:
        if potential_sub and potential_parent:
            potential_sub.resolve().relative_to(potential_parent.resolve())
            return True
        return False
    except ValueError:
        return False


# All formats namer can handle, the target_extensions of the default config
VIDEO_EXTENSIONS = frozenset(
    'mp4 mkv avi mov flv m4v wmv webm ts m2ts mts mpg mpeg divx 3gp ogv asf f4v vob rm rmvb 3g2 qt mk3d ogm mpe m2t tp trp mxf wtv dv'.split()
)


def is_nameless(path: Path) -> bool:
    """
    Whether nothing but the extension is left of the name ('.mp4'): that is a hidden file without an extension.
    """
    return path.name[:1] == '.' and path.name[1:].lower() in VIDEO_EXTENSIONS


def is_movie_of_ignored_format(path: Path, config: NamerConfig) -> bool:
    """
    A movie namer could handle, if only target_extensions had its extension, or if it had a name.
    """
    extension = path.suffix.lower()[1:]
    if not is_nameless(path) and (extension in config.target_extensions or extension not in VIDEO_EXTENSIONS):
        return False

    return path.is_file() and path.stat().st_size / (1024 * 1024) >= config.min_file_size


def is_interesting_movie(path: Optional[Path], config: NamerConfig) -> bool:
    # the name first: folders hold thousands of pictures, and the disk has to be asked for the rest
    if not path or path.suffix.lower()[1:] not in config.target_extensions:
        return False

    return path.is_file() and path.stat().st_size / (1024 * 1024) >= config.min_file_size


def _is_unfinished_movie(path: Path, config: NamerConfig) -> bool:
    """
    A movie rsync is still writing or had to give up, unless the whole one is there as well.
    """
    found = RSYNC_PART.fullmatch(path.name)
    extension = Path(found[1]).suffix.lower()[1:] if found else ''
    if not found or (extension not in config.target_extensions and extension not in VIDEO_EXTENSIONS) or path.with_name(found[1]).exists():
        return False

    return path.is_file() and path.stat().st_size / (1024 * 1024) >= config.min_file_size


def is_pack(directory: Optional[Path], config: NamerConfig) -> bool:
    """
    A directory is handled as one scene: only its largest movie is named, the others are deleted or end up
    beside it. So one with more than one movie (at least min_file_size) must not be processed. Movies of formats
    missing in target_extensions count as well: they would be deleted just the same.
    A sample does not count: named so (file or folder below the directory) and at most a quarter of the largest movie.
    A movie rsync has not finished (yet) does.
    """
    if not directory or not directory.is_dir():
        return False

    def is_movie(file: Path) -> bool:
        return is_interesting_movie(file, config) or is_movie_of_ignored_format(file, config) or _is_unfinished_movie(file, config)

    sizes = {file: file.stat().st_size for file in directory.rglob('*') if is_movie(file)}
    return len(_without_samples(sizes, directory)) > 1


def _without_samples(sizes: Dict[Path, int], directory: Path) -> Dict[Path, int]:
    largest = max(sizes.values(), default=0)
    return {file: size for file, size in sizes.items() if size * 4 > largest or not SAMPLE.search(str(file.relative_to(directory)))}


# More are no faster on mergerfs
LOOKS_AT_ONCE = 4


def gather_target_files_from_dir(dir_to_scan: Path, config: NamerConfig, parse_names: bool = True) -> Iterable[Command]:
    """
    Find files to process in a target directory. Without parse_names the commands have no parsed_file: for lists only.
    """
    if dir_to_scan and dir_to_scan.is_dir() and dir_to_scan.exists():
        logger.info('Scanning dir {} for sub-dirs/files to process', dir_to_scan)
        # the list tells directories from files, asking for each file takes 0.1 ms on mergerfs: not for the logs at all,
        # and for several others at the same time
        with os.scandir(dir_to_scan) as entries:
            files = [dir_to_scan / entry.name for entry in entries if entry.is_dir() or Path(entry.name).suffix.lower()[1:] in config.target_extensions]
        with ThreadPoolExecutor(LOOKS_AT_ONCE) as pool:
            commands = list(pool.map(lambda file: make_command(file, config, parse_name=parse_names), files))
        return [command for command in commands if command]

    return []


def __exact_command(target_movie_file: Path, target_dir: Optional[Path], config: NamerConfig, parse_name: bool = True) -> Command:
    """
    Given a target movie file and a target containing directory, parse appropriate names as determined by
    config, aka, "prefer_dir_name_if_available".
    """
    command = Command()
    command.target_directory = target_dir
    command.target_movie_file = target_movie_file
    command.parsed_dir_name = bool(target_dir and config.prefer_dir_name_if_available)
    command.config = config
    name = target_movie_file.name

    parsed_dir_name = False
    if target_dir and config.prefer_dir_name_if_available:
        name = target_dir.name + target_movie_file.suffix
        parsed_dir_name = True

    if parse_name:
        command.parsed_file = parse_file_name(name, config)
    command.parsed_dir_name = parsed_dir_name

    return command


def find_target_file(root_dir: Path, config: NamerConfig) -> Optional[Path]:
    """
    The movie of a directory: of the preferred extension (order of target_extensions), and the largest of those.
    Samples and files below min_file_size count only if there is nothing else: a small sample.mp4 beside the movie.mkv
    was taken for the movie, and the directory was never processed.
    """
    sizes = {file: file.stat().st_size for file in root_dir.rglob('*') if file.suffix.lower()[1:] in config.target_extensions and file.is_file()}
    large_enough = {file: size for file, size in sizes.items() if is_interesting_movie(file, config)}
    movies = _without_samples(large_enough or sizes, root_dir)

    return min(movies, key=lambda file: (config.target_extensions.index(file.suffix.lower()[1:]), -movies[file]), default=None)


def make_command(input_file: Path, config: NamerConfig, nfo: bool = False, inplace: bool = False, uuid: Optional[str] = None, ignore_file_restrictions: bool = False, is_auto: bool = True, parse_name: bool = True) -> Optional[Command]:
    """
    after finding target directory and target movie from input, returns file name descriptors.
    """
    target_dir = input_file if input_file.is_dir() else None
    target_movie = find_target_file(input_file, config) if target_dir else input_file
    if not target_movie:
        return None

    # before parsing the name: the failed dir holds a log beside each movie, parsed for nothing before
    if not ignore_file_restrictions and not is_interesting_movie(target_movie, config):
        return None

    target_file = __exact_command(target_movie, target_dir, config, parse_name)
    target_file.input_file = input_file
    target_file.tpdb_id = uuid
    target_file.write_from_nfos = nfo
    target_file.inplace = inplace
    target_file.is_auto = is_auto

    return target_file


def make_command_relative_to(input_dir: Path, relative_to: Path, config: NamerConfig, nfo: bool = False, inplace: bool = False, uuid: Optional[str] = None, is_auto: bool = True) -> Optional[Command]:
    """
    Ensure we are going to handle the directory relative to another directory, rather than just the file
    specified
    """
    if is_relative_to(input_dir, relative_to):
        relative_path = input_dir.resolve().relative_to(relative_to.resolve())
        if relative_path:
            target_file = relative_to / relative_path.parts[0]
            return make_command(target_file, config, nfo, inplace, uuid, is_auto=is_auto)

    return None


def get_inplace_name_template_by_type(config: NamerConfig, scene_type: Optional[SceneType] = None):
    name_template = None
    if scene_type:
        if scene_type == SceneType.SCENE:
            name_template = config.inplace_name_scene
        elif scene_type == SceneType.MOVIE:
            name_template = config.inplace_name_movie
        elif scene_type == SceneType.JAV:
            name_template = config.inplace_name_jav

    if not name_template:
        name_template = config.inplace_name

    return name_template


def get_new_relative_path_name_template_by_type(config: NamerConfig, scene_type: Optional[SceneType] = None):
    name_template = None
    if scene_type:
        if scene_type == SceneType.SCENE:
            name_template = config.new_relative_path_name_scene
        elif scene_type == SceneType.MOVIE:
            name_template = config.new_relative_path_name_movie
        elif scene_type == SceneType.JAV:
            name_template = config.new_relative_path_name_jav

    if not name_template:
        name_template = config.new_relative_path_name

    return name_template


def main(arg_list: List[str]):
    """
    Attempt to parse a name.
    """
    description = 'You are using the file name parser of the Namer project. Expects a single input, and will output the contents of FileInfo, which is the internal input to the namer_metadatapi.py script. Output will be the representation of that FileInfo.\n'
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument('-f', '--file', help='String to parse for name parts', required=True)
    parser.add_argument('-c', '--configfile', help='override location for a configuration file.', type=Path)
    args = parser.parse_args(arg_list)
    target = Path(args.file).resolve()
    config_file = Path(args.configfile).resolve()
    target_file = make_command(target, default_config(config_file))
    if target_file:
        print(target_file.parsed_file)


if __name__ == '__main__':
    main(arg_list=sys.argv[1:])

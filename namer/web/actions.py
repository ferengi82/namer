"""
Helper functions to tie in to namer's functionality.
"""

import gzip
import math
import os
import re
import shutil
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from functools import lru_cache
from pathlib import Path
from queue import Queue
from threading import Lock
from typing import Dict, List, Optional

import jsonpickle
import orjson
from loguru import logger
from werkzeug.routing import Rule

from namer.command import LOOKS_AT_ONCE, Command, gather_target_files_from_dir, is_interesting_movie, is_relative_to
from namer.comparison_results import ComparisonResults, SceneType
from namer.configuration import NamerConfig
from namer.fileinfo import FileInfo, _plain_spaces, parse_file_name
from namer.metadataapi import __build_url, __evaluate_match, __metadataapi_response_to_data, __request_response_json_object
from namer.namer import calculate_phash
from namer.videophash import PerceptualHash
from namer.videophash.videophash import is_mpeg_container


class SearchType(str, Enum):
    ANY = 'Any'
    SCENES = 'Scenes'
    MOVIES = 'Movies'
    JAV = 'JAV'


def has_no_empty_params(rule: Rule) -> bool:
    """
    Currently unused, useful to inspect Flask rules.
    """
    defaults = rule.defaults if rule.defaults is not None else ()
    arguments = rule.arguments if rule.arguments is not None else ()
    return len(defaults) >= len(arguments)


def get_failed_files(config: NamerConfig) -> List[Dict]:
    """
    Get failed files to rename.
    """
    commands = list(gather_target_files_from_dir(config.failed_dir, config, False))
    files = commands_to_file_infos(commands, config)

    # forget files no longer there
    movies = {command.target_movie_file for command in commands}
    logs = {_log_of(movie) for movie in movies}
    for kept, present in ((_summaries, logs), (_durations, movies)):
        for gone in [path for path in kept if path not in present]:
            kept.pop(gone, None)

    return files


def warm_up_failed_files(config: NamerConfig):
    """Reads the failed dir once in the background, so even the first look at the failed page is quick"""
    try:
        get_failed_files(config)
    except Exception as error:  # only a head start
        logger.warning('Could not read the failed dir ahead: {}', error)


def get_queued_files(queue: Queue, config: NamerConfig, queue_limit: int = 100) -> List[Dict]:
    """
    Get queued files.
    """
    queue_items = list(queue.queue)[:queue_limit]
    return commands_to_file_infos([item for item in queue_items if item is not None], config)


def get_queue_size(queue: Queue) -> int:
    return queue.qsize()


def commands_to_file_infos(commands: List[Command], config: NamerConfig) -> List[Dict]:
    """
    Leaves out files moved or deleted since they were listed, one of them must not take down the whole page.
    """
    failed_root = config.failed_dir.resolve() if config.failed_dir else None

    def to_file_info(command: Command) -> Optional[Dict]:
        try:
            return command_to_file_info(command, config, failed_root)
        except FileNotFoundError:
            logger.debug('No longer there: {}', command.target_movie_file)
            return None

    if _has_new_files(commands, config):
        # the page may be opened while the start still reads the failed dir: wait for it, rather than do it twice
        with _reading_new_files, ThreadPoolExecutor(_READERS) as pool:
            files = list(pool.map(to_file_info, commands))
    else:
        with ThreadPoolExecutor(LOOKS_AT_ONCE) as pool:
            files = list(pool.map(to_file_info, commands))

    return [file for file in files if file]


def _has_new_files(commands: List[Command], config: NamerConfig) -> bool:
    """Failed files whose log was not read and whose duration was not asked for yet, both take a while"""
    if not (config.failed_dir and config.write_namer_failed_log and config.add_columns_from_log):
        return False

    movies = [command.target_movie_file for command in commands]
    return any(movie not in _durations and _log_of(movie) not in _summaries and movie.is_relative_to(config.failed_dir) for movie in movies)


def _log_of(movie: Path) -> Path:
    return movie.with_name(movie.stem + '_namer.json.gz')


def command_to_file_info(command: Command, config: NamerConfig, failed_root: Optional[Path] = None) -> Dict:
    stat = command.target_movie_file.stat()

    # thousands of files are asked at once: every resolve() looks at each directory of the path
    if command.config is not config or not failed_root:
        failed_root = command.config.failed_dir.resolve() if command.config.failed_dir else None
    movie = command.target_movie_file.resolve()
    sub_path = str(movie.relative_to(failed_root)) if failed_root and movie.is_relative_to(failed_root) else None
    res = {
        'file': sub_path,
        'name': command.target_directory.stem if command.parsed_dir_name and command.target_directory else command.target_movie_file.stem,
        'ext': command.target_movie_file.suffix[1:].upper(),
        'update_time': int(stat.st_mtime),
        'size': stat.st_size,
    }

    log_file, log_stat = _log_of(command.target_movie_file), None
    if config and config.write_namer_failed_log and (config.add_columns_from_log or config.add_complete_column) and sub_path:
        try:
            log_stat = log_file.stat()
        except OSError:
            pass  # no log

    percentage, phash, oshash, duration, duration_match = 0.0, '', '', 0, None
    if config and config.write_namer_failed_log and config.add_columns_from_log and sub_path:
        summary = log_summary(log_file, log_stat) if log_stat else None
        scene_duration = None
        if summary:
            percentage, phash, oshash, duration, scene_duration = summary

        if not duration:
            duration = movie_duration(command.target_movie_file, stat.st_size, stat.st_mtime, config)

        if duration and scene_duration:
            duration_match = 'match' if abs(duration - scene_duration) <= 2 else 'mismatch'

    res['percentage'] = percentage
    res['phash'] = phash
    res['oshash'] = oshash
    res['duration'] = duration
    res['duration_match'] = duration_match

    res['log_time'] = int(log_stat.st_ctime) if log_stat and config.add_complete_column else 0

    return res


def metadataapi_responses_to_webui_response(responses: Dict, config: NamerConfig, file: str, phash: Optional[PerceptualHash] = None, duration: Optional[int] = None) -> List:
    file = Path(file)
    file_name = file.stem
    if not file.suffix and config.target_extensions:
        file_name += '.' + config.target_extensions[0]

    file_infos = []
    for url, response in responses.items():
        if response and response.strip() != '':
            json_obj = orjson.loads(response)
            formatted = orjson.dumps(orjson.loads(response), option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS).decode('UTF-8')
            name_parts = parse_file_name(file_name, config)
            file_infos.extend(__metadataapi_response_to_data(json_obj, url, formatted, name_parts, config))

    files = []
    for scene_data in file_infos:
        scene = __evaluate_match(scene_data.original_parsed_filename, scene_data, config, phash).as_dict()
        scene.update(
            {
                'name_parts': scene_data.original_parsed_filename,
                'local_duration': phash.duration if phash else duration,
                'looked_up': {
                    'uuid': scene_data.uuid,
                    'type': scene_data.type.value,
                    'name': scene_data.name,
                    'date': scene_data.date,
                    'poster_url': scene_data.poster_url,
                    'background_url': scene_data.background_url,
                    'site': scene_data.site,
                    'network': scene_data.network,
                    'performers': scene_data.performers,
                    'duration': scene_data.duration,
                },
            }
        )
        files.append(scene)

    return files


# With the characters before it: '_4K', ' (4K)', '.2160p'. The search for names takes it for a word of the title
_RESOLUTION = re.compile(r'(?:^|[\s._\-(\[]+)(?:[1-9]k|[0-9]{3,4}p)(?![^\W_])[)\]]*', re.IGNORECASE)


def _without_resolution(query: str) -> str:
    query = _plain_spaces(query)
    return _RESOLUTION.sub('', query).strip(' ._-') or query


def _duration_of_failed(file: Optional[str], config: NamerConfig) -> Optional[int]:
    movie = (config.failed_dir / file).resolve() if file else None
    if not movie or not is_relative_to(movie, config.failed_dir.resolve()) or not movie.is_file():
        return None

    stat = movie.stat()
    return movie_duration(movie, stat.st_size, stat.st_mtime, config) or None


def get_search_results(query: str, search_type: SearchType, file: str, config: NamerConfig, page: int = 1) -> Dict:
    """
    Search results for user selection.
    """

    query = _without_resolution(query)
    responses = {}
    if search_type == SearchType.ANY or search_type == SearchType.SCENES:
        url = __build_url(config, name=query, page=page, scene_type=SceneType.SCENE)
        responses[url] = __request_response_json_object(url, config)

    if search_type == SearchType.ANY or search_type == SearchType.MOVIES:
        url = __build_url(config, name=query, page=page, scene_type=SceneType.MOVIE)
        responses[url] = __request_response_json_object(url, config)

    if search_type == SearchType.ANY or search_type == SearchType.JAV:
        url = __build_url(config, name=query, page=page, scene_type=SceneType.JAV)
        responses[url] = __request_response_json_object(url, config)

    files = metadataapi_responses_to_webui_response(responses, config, query, duration=_duration_of_failed(file, config))

    res = {
        'file': file,
        'files': files,
    }

    return res


def get_phash_results(file: str, search_type: SearchType, config: NamerConfig) -> Dict:
    """
    Search results by phash for user selection.
    """

    phash_file = config.failed_dir / file
    if not phash_file.is_file():
        return {}

    phash = calculate_phash(phash_file, config)
    if not phash and is_mpeg_container(phash_file):
        # as the automatic search does it: H.264 in ts often has no key picture after the last screenshot
        phash = config.vph_alt.get_hashes(phash_file, max_workers=config.max_ffmpeg_workers, use_gpu=bool(config.use_gpu), exact=True)
    if not phash:
        # a search without a condition answers with any scenes
        return {'file': file, 'files': []}

    responses = {}
    if search_type == SearchType.ANY or search_type == SearchType.SCENES:
        url = __build_url(config, phash=phash, scene_type=SceneType.SCENE)
        responses[url] = __request_response_json_object(url, config)

    if search_type == SearchType.ANY or search_type == SearchType.MOVIES:
        url = __build_url(config, phash=phash, scene_type=SceneType.MOVIE)
        responses[url] = __request_response_json_object(url, config)

    if search_type == SearchType.ANY or search_type == SearchType.JAV:
        url = __build_url(config, phash=phash, scene_type=SceneType.JAV)
        responses[url] = __request_response_json_object(url, config)

    files = metadataapi_responses_to_webui_response(responses, config, file, phash)

    res = {
        'file': file,
        'files': files,
    }

    return res


def delete_file(file_name_str: str, config: NamerConfig) -> bool:
    """
    Delete selected file.
    """
    file_name = config.failed_dir / file_name_str
    if not is_acceptable_file(file_name, config) or not config.allow_delete_files:
        return False

    if config.del_other_files and file_name.is_dir():
        target_name = config.failed_dir / Path(file_name_str).parts[0]
        shutil.rmtree(target_name)
    else:
        log_file = file_name.parent / (file_name.stem + '_namer.json.gz')
        if log_file.is_file():
            log_file.unlink()

        file_name.unlink()

    return not file_name.is_file()


# The failed page shows a few values of every log. Decoding 2,483 logs with jsonpickle took 31 s per page on
# namer-kink, nearly all of it to build thousands of objects nobody looks at. So the values are read from the JSON itself,
# and kept per file until the log changes.
_READERS = 8
_reading_new_files = Lock()
_summaries: Dict[Path, tuple] = {}
_durations: Dict[Path, tuple] = {}


def log_summary(file: Path, stat: os.stat_result) -> Optional[tuple]:
    """(percentage, phash, oshash, duration, scene_duration) of a failed file's log, or None if it has none"""
    key = (stat.st_size, stat.st_mtime)
    kept = _summaries.get(file)
    if kept and kept[0] == key:
        return kept[1]

    try:
        summary = _read_summary(file)
    except Exception as error:  # a log cut off (namer stopped while writing it) must not take down the whole page
        logger.warning('Unreadable log {}: {}', file, error)
        summary = None
    _summaries[file] = (key, summary)
    return summary


def _read_summary(file: Path) -> Optional[tuple]:
    try:
        return _summary_from_json(orjson.loads(gzip.decompress(file.read_bytes())))
    except (AttributeError, LookupError, TypeError, ValueError):
        # of an older version, empty or damaged
        log_data = _decode_failed_log_file(file)
        return _summary_from_results(log_data) if log_data else None


def _summary_from_json(log: dict) -> tuple:
    """
    What _summary_from_results returns, from the JSON jsonpickle writes. Raises an error for all it does not know.
    """
    results, fileinfo = log['results'], log['fileinfo']
    for item in results:
        _check_type(item, 'ComparisonResult')

    if fileinfo is not None and 'py/id' in fileinfo:
        # the same object as in the results, where the first one has it in full
        if any(item['name_parts'] != fileinfo for item in results[1:]):
            raise ValueError('Not the one of the results')
        fileinfo = results[0]['name_parts']

    percentage, scene_duration, phash, oshash, duration = 0.0, None, '', '', 0
    if results:
        percentage = max(_percentage(distance, _number(item['name_match'])) for distance, item in zip(_phash_distances(results), results))
        scene_duration = _number(_check_type(results[0]['looked_up'], 'LookedUpFileInfo')['duration'])

    hashes = _check_type(fileinfo, 'FileInfo')['hashes'] if fileinfo is not None else None
    if hashes is not None:
        _check_type(hashes, 'PerceptualHash')
        phash = _phash_from_json(_check_type(hashes['phash'], 'ImageHash')['hash'])
        oshash, duration = hashes['oshash'], _number(hashes['duration'])
        if not isinstance(oshash, str):
            raise TypeError('Not a hash')

    return percentage, phash, oshash, duration, scene_duration


def _check_type(value: dict, name: str) -> dict:
    if value['py/object'].rpartition('.')[2] != name:
        raise TypeError(f'Not a {name}')
    return value


def _number(value):
    if value is not None and not isinstance(value, (int, float)):
        raise TypeError('Not a number')
    return value


def _phash_distances(results: List[dict]) -> List[Optional[int]]:
    """None, a number, or one of numpy: [function scalar, (type, bytes)], where only the first one has its type in full"""
    distances: List[Optional[int]] = []
    described, type_id = False, None
    for item in results:
        value = item['phash_distance']
        if isinstance(value, dict):
            function, arguments = value['py/reduce']
            kind, data = arguments['py/tuple']
            if 'py/reduce' in kind:
                described = kind['py/reduce'][1]['py/tuple'][0] == 'i8' and kind['py/reduce'][2]['py/tuple'][1] == '<'
            elif type_id is None:
                type_id = kind['py/id']

            number = b64decode(data['py/b64'])
            if not described or len(number) != 8 or kind.get('py/id', type_id) != type_id or not function['py/function'].endswith('.scalar'):
                raise TypeError('Not a number')
            value = int.from_bytes(number, 'little', signed=True)
        distances.append(_number(value))

    return distances


def _phash_from_json(array: dict) -> str:
    """64 bits as an array of numpy: [function, arguments, (version, shape, type, by columns, bytes)]"""
    _, shape, kind, by_columns, data = array['py/reduce'][2]['py/tuple']
    bits = b64decode(data['py/b64'])
    if shape['py/tuple'] != [8, 8] or kind['py/reduce'][1]['py/tuple'][0] != 'b1' or by_columns or len(bits) != 64:
        raise TypeError('Not a phash')
    return f"{int(''.join('1' if bit else '0' for bit in bits), 2):016x}"


def _percentage(phash_distance, name_match) -> float:
    return 100 - phash_distance * 2.5 if phash_distance is not None and phash_distance <= 8 else name_match


def _summary_from_results(log_data: ComparisonResults) -> tuple:
    percentage, scene_duration, phash, oshash, duration = 0.0, None, '', '', 0
    if log_data.results:
        percentage = max(_percentage(item.phash_distance, item.name_match) for item in log_data.results)
        scene_duration = log_data.results[0].looked_up.duration

    if log_data.fileinfo and log_data.fileinfo.hashes:
        phash = str(log_data.fileinfo.hashes.phash)
        oshash = log_data.fileinfo.hashes.oshash
        duration = log_data.fileinfo.hashes.duration

    return percentage, phash, oshash, duration, scene_duration


def movie_duration(file: Path, size: int, mtime: float, config: NamerConfig) -> int:
    """Seconds of a movie by ffprobe, kept per file: asked on every load of the failed page"""
    kept = _durations.get(file)
    if kept and kept[0] == (size, mtime):
        return kept[1]

    duration = 0
    try:
        probe = config.ffmpeg.ffprobe(file)
        if probe:
            duration = int(probe.get_format().duration)
    except Exception:
        pass

    _durations[file] = ((size, mtime), duration)
    return duration


def read_failed_log_file(name: str, config: NamerConfig) -> Optional[ComparisonResults]:
    file = config.failed_dir / name
    file = file.parent / (file.stem + '_namer.json.gz')

    res: Optional[ComparisonResults] = None
    if file.is_file():
        try:
            res = _read_failed_log_file(file, file.stat().st_size, file.stat().st_mtime)
        except Exception as error:
            logger.warning('Unreadable log {}: {}', file, error)

    return res


@lru_cache(maxsize=16)
def _read_failed_log_file(file: Path, file_size: int, file_update: float) -> Optional[ComparisonResults]:
    return _decode_failed_log_file(file)


def _decode_failed_log_file(file: Path) -> Optional[ComparisonResults]:
    res: Optional[ComparisonResults] = None
    if file.is_file():
        data = gzip.decompress(file.read_bytes())
        decoded = jsonpickle.decode(data, keys=False)
        if decoded and isinstance(decoded, ComparisonResults):
            for item in decoded.results:
                if not hasattr(item, 'phash_distance'):
                    item.phash_distance = 0 if hasattr(item, 'phash_match') and getattr(item, 'phash_match') else None  # noqa: B009

                if not hasattr(item, 'phash_duration'):
                    item.phash_duration = None

                if not hasattr(item.looked_up, 'hashes'):
                    item.looked_up.hashes = []

                if item.looked_up.performers:
                    for performer in item.looked_up.performers:
                        if not hasattr(performer, 'alias'):
                            performer.alias = None

            if not hasattr(decoded, 'fileinfo'):
                decoded.fileinfo = FileInfo()

            res = decoded

    return res


def is_acceptable_file(file: Path, config: NamerConfig) -> bool:
    """
    Checks if a file belong to namer.
    """
    return is_relative_to(file, config.failed_dir) and file.is_file() and is_interesting_movie(file, config)


def human_format(num):
    if num == 0:
        return '0'

    size = 1000
    size_name = ('', 'K', 'M', 'B', 'T')
    i = int(math.floor(math.log(num, size)))
    p = math.pow(size, i)
    s = str(round(num / p, 2))
    s = s.rstrip('0').rstrip('.')

    return f'{s}{size_name[i]}'

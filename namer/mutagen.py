"""
Updates mp4 files with metadata tags readable by Plex and Apple TV App.
"""

import contextlib
import errno
import os
import shutil
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO, Callable, List, Optional
from xml.sax.saxutils import escape

import mutagen._util
from loguru import logger
from mutagen import PaddingInfo
from mutagen.mp4 import MP4, Atoms, MP4Cover, MP4StreamInfoError

from namer.comparison_results import LookedUpFileInfo
from namer.configuration import NamerConfig
from namer.ffmpeg import FFMpeg, FFProbeResults, part_of
from namer.moviexml import xml_text
from namer.unfinished import writing


# mutagen writes iTunes atoms into any ISO base media file; m4v is the same container as mp4
TAGGABLE_SUFFIXES = ('.mp4', '.m4v')

# A file whose moov atom sits in front (faststart, as videoconvert writes them) has no room for our tags and poster:
# mutagen moves the whole movie behind it, by default 1 MiB at a time. On mergerfs that took 59 s for a 1.9 GB file,
# with 16 MiB 14 s (22.7 s and 5.0 s from the page cache).
MOVE_BUFFER_BYTES = 16 * 1024 * 1024
_move_bytes = mutagen._util.move_bytes


def _move_bytes_in_large_steps(fobj, dest: int, src: int, count: int, BUFFER_SIZE: int = MOVE_BUFFER_BYTES) -> None:  # noqa: N803
    _move_bytes(fobj, dest, src, count, max(BUFFER_SIZE, MOVE_BUFFER_BYTES))


# resize_bytes looks move_bytes up in its module at each call
mutagen._util.move_bytes = _move_bytes_in_large_steps


def _keep_padding(info: PaddingInfo, behind: int = 0) -> int:
    """
    Padding for mutagen: it shrinks what it finds too large, for which everything behind would have to move. New padding
    depends on the size of the file, behind is the part of it that mutagen does not see.
    """
    return info.padding if info.padding >= 0 else PaddingInfo(info.padding, info.size + behind).get_default_padding()


# From this size on the blocks of a movie are taken over where the file system can do that
LARGE_MOVIE = 64 * 1024 * 1024
_NO_ROOM = (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC))


def _block_size(file: Path) -> int:
    """
    Blocks are shared as a whole, so the movie data has to move by a multiple of them. zfs reports at most 128 KiB, its
    records may have 1 MiB.
    """
    return 4096 if getattr(file.stat(), 'st_blksize', 4096) <= 4096 else 1024 * 1024


def _take_over_blocks(source: BinaryIO, target: BinaryIO, start: int, shift: int, size: int, block: int) -> int:
    """
    Has the file system copy the movie data (zfs, btrfs and xfs only refer to the blocks already there, a file server
    copies them itself). Returns up to where that worked, the rest has to be copied.
    """
    if not hasattr(os, 'copy_file_range'):
        return start

    source.seek(start)
    target.write(source.read(min(-start % block, size - start)))
    target.flush()
    position = source.tell()
    while position < size:
        try:
            count = os.copy_file_range(source.fileno(), target.fileno(), min(size - position, 1024**3), position, position + shift)
        except OSError as error:
            if error.errno in _NO_ROOM:
                raise
            logger.debug('Blocks not taken over: {}', error)
            break
        if not count:
            break
        position += count

    return position


def _check_copy(source: BinaryIO, part: Path, start: int, shift: int, size: int):
    """The movie is replaced by this file: samples of it have to be the same"""
    length = 64 * 1024
    with open(part, 'rb') as copy:
        if copy.seek(0, os.SEEK_END) != size + shift:
            raise OSError(errno.EIO, 'The tagged copy is incomplete')
        for sample in range(9):
            position = start + max(size - start - length, 0) * sample // 8
            source.seek(position)
            copy.seek(position + shift)
            if source.read(length) != copy.read(length):
                raise OSError(errno.EIO, 'The tagged copy differs from the movie')


def _replace_movie(mp4: Path, write: Callable[[Path], None]):
    part = part_of(mp4)
    try:
        with writing(part):
            write(part)
            shutil.copystat(mp4, part)
            if hasattr(os, 'chown'):
                with contextlib.suppress(OSError):
                    os.chown(part, mp4.stat().st_uid, mp4.stat().st_gid)
                    # chown takes the setgid bit
                    shutil.copymode(mp4, part)
            os.utime(part)  # it is changed now
            part.replace(mp4)
    except BaseException:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
        raise


def save_tags(video: MP4, mp4: Path):
    """
    Writes the tags to the movie. With its index (moov) in front, the whole movie has to move to make room for them. In
    place that destroyed the movie if namer was killed meanwhile (docker stop), and there is no other copy at that time:
    a new file is written instead, which then replaces the movie.
    """
    with open(mp4, 'rb') as file:
        atoms = Atoms(file).atoms
        index = next((atom.offset for atom in atoms if atom.name == b'moov'), None)
        media = [atom for atom in atoms if atom.name in (b'mdat', b'moof')]
        if index is None or not any(atom.offset > index for atom in media):
            # nothing to move but the end of the file
            video.save(mp4, padding=_keep_padding)
            return

        # all that has to change is in front of the pictures. Not so if fragmented, or with some of them in front of moov
        head: Optional[bytes] = None
        head_size = media[0].offset
        if head_size > index and not any(atom.name == b'moof' for atom in media):
            file.seek(0)
            old_head = file.read(head_size)
            size = mp4.stat().st_size

            def new_head(extra: int = 0) -> bytes:
                buffer = BytesIO(old_head)
                video.save(buffer, padding=lambda info: _keep_padding(info, size - head_size) + extra)
                return buffer.getvalue()

            head = new_head()
            block = _block_size(mp4)
            to_next_block = (head_size - len(head)) % block
            if size >= LARGE_MOVIE and len(head) != head_size and to_next_block:
                head = new_head(to_next_block)

    if head is not None and len(head) == head_size:
        with open(mp4, 'r+b') as file:
            file.write(head)
        return

    def write(part: Path):
        if head is None:
            shutil.copyfile(mp4, part)
            video.save(part, padding=_keep_padding)
            return

        with open(mp4, 'rb') as source, open(part, 'wb') as target:
            target.write(head)
            shift = len(head) - head_size
            position = head_size
            if size >= LARGE_MOVIE:
                position = _take_over_blocks(source, target, head_size, shift, size, block)
            if position < size:
                source.seek(position)
                target.seek(position + shift)
                shutil.copyfileobj(source, target, MOVE_BUFFER_BYTES)
            target.flush()
            if size >= LARGE_MOVIE:
                _check_copy(source, part, head_size, shift, size)

    needed = mp4.stat().st_size + (len(head) if head else MOVE_BUFFER_BYTES)
    if shutil.disk_usage(mp4.parent).free >= needed:
        try:
            _replace_movie(mp4, write)
            return
        except OSError as error:
            # a pool of disks (mergerfs) reports the free space of all of them, the one written to may be full
            if error.errno not in _NO_ROOM:
                raise

    logger.warning('No room for a second copy of {}, tagging it in place', mp4)
    video.save(mp4, padding=_keep_padding)


def resolution_to_hdv_setting(resolution: Optional[int]) -> int:
    """
    Using the resolution (height) of a video stream return the atom value for hd video
    """
    if not resolution:
        return 0
    elif resolution >= 2160:
        return 3
    elif resolution >= 1080:
        return 2
    elif resolution >= 720:
        return 1

    return 0


def set_single_if_not_none(video: MP4, atom: str, value: Any):
    """
    Set a single atom on the video if it is not None.
    """
    video[atom] = [value] if value is not None else []


def set_array_if_not_none(video: MP4, atom: str, value: List[str]):
    """
    Set an array atom on the video if it is not None.
    """
    video[atom] = value if value is not None else []


def get_mp4_if_possible(mp4: Path, ffmpeg: FFMpeg) -> MP4:
    """
    Attempt to read a mp4 file to prepare for edit.
    """
    try:
        video = MP4(mp4)
    except MP4StreamInfoError:
        ffmpeg.attempt_fix_corrupt(mp4)
        video = MP4(mp4)

    return video


@logger.catch
def update_mp4_file(mp4: Path, looked_up: LookedUpFileInfo, poster: Optional[Path], ffprobe_results: Optional[FFProbeResults], config: NamerConfig):
    # pylint: disable=too-many-statements
    """
    us-tv|TV-MA|600|
    us-tv|TV-14|500|
    us-tv|TV-PG|400|
    us-tv|TV-G|300|
    us-tv|TV-Y|200|
    us-tv|TV-Y7|100|
    us-tv||0|

    mpaa|UNRATED|600|
    mpaa|NC-17|500|
    mpaa|R|400|
    mpaa|PG-13|300|
    mpaa|PG|200|
    mpaa|G|100|
    mpaa|XXX|0|
    """

    logger.info('Updating audio and tags for: {}', mp4)
    success = config.ffmpeg.update_audio_stream_if_needed(mp4, config.language)
    if not success:
        logger.info('Could not process audio or copy {}', mp4)

    logger.info('Updating atom tags on: {}', mp4)
    if mp4 and mp4.exists():
        video: MP4 = get_mp4_if_possible(mp4, config.ffmpeg)
        video.clear()
        set_single_if_not_none(video, '\xa9nam', looked_up.name)
        video['\xa9day'] = [looked_up.date + 'T09:00:00Z'] if looked_up.date else []

        if config.enable_metadataapi_genres:
            set_array_if_not_none(video, '\xa9gen', looked_up.tags)
        else:
            set_array_if_not_none(video, 'keyw', looked_up.tags)
            set_single_if_not_none(video, '\xa9gen', config.default_genre)

        set_single_if_not_none(video, 'tvnn', looked_up.site)
        set_single_if_not_none(video, '\xa9alb', looked_up.site)
        video['stik'] = [9]  # Movie

        if ffprobe_results:
            stream = ffprobe_results.get_default_video_stream()
            if stream:
                resolution = resolution_to_hdv_setting(stream.height)
                set_single_if_not_none(video, 'hdvd', resolution)

        set_single_if_not_none(video, 'ldes', looked_up.description)
        set_single_if_not_none(video, '\xa9cmt', looked_up.source_url)
        video['----:com.apple.iTunes:iTunEXTC'] = 'mpaa|XXX|0|'.encode('UTF-8', errors='ignore')
        itunes_movie = '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>'
        # values must be escaped: an '&' in a url or a name made the plist invalid, and players dropped the cast
        itunes_movie += f'<key>copy-warning</key><string>{_xml(looked_up.source_url)}</string>'
        itunes_movie += f'<key>studio</key> <string>{_xml(looked_up.site)}</string>'
        itunes_movie += f'<key>tpdbid</key> <string>{_xml(looked_up.look_up_site_id)}</string>'
        itunes_movie += '<key>cast</key> <array>'

        for performer in looked_up.performers:
            if performer.name:
                performer_name = f'{performer.name} ({performer.disambiguation})' if config.use_disambiguation and performer.disambiguation else performer.name

                itunes_movie += f'<dict> <key>name</key> <string>{_xml(performer_name)}</string>'
                if performer.role:
                    itunes_movie += f'<key>role</key> <string>{_xml(performer.role)}</string>'
                itunes_movie += '</dict>'

        itunes_movie += '</array>'
        itunes_movie += '<key>codirectors</key> <array></array>'
        itunes_movie += '<key>directors</key> <array></array>'
        itunes_movie += '<key>screenwriters</key><array></array>'
        itunes_movie += '</dict></plist>'
        video['----:com.apple.iTunes:iTunMOVI'] = itunes_movie.encode('UTF-8', errors='ignore')
        add_poster(poster, video)
        save_tags(video, mp4)
        logger.info('Updated atom tags: {}', mp4)
    else:
        logger.warning('Can not update tags of a non-existent file: {}', mp4)


def _xml(value: Any) -> str:
    return escape(xml_text(value)) if value is not None else ''


def add_poster(poster, video):
    """
    Adds a poster to the mp4 metadata if available and correct format.
    """
    if poster:
        with open(poster, 'rb') as file:
            ext = poster.suffix.upper()
            image_format = None
            if ext in ['.JPEG', '.JPG']:
                image_format = MP4Cover.FORMAT_JPEG
            elif ext == '.PNG':
                image_format = MP4Cover.FORMAT_PNG

            if image_format:
                video['covr'] = [MP4Cover(file.read(), image_format)]

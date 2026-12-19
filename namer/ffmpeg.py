"""
ffmpeg is access through this file, it is used to find the video stream's resolution,
and update audio streams "Default" setting.   Apple video players require there be
only one default audio stream, and this script lets you set it with the correct language
code if there are more than one audio streams and if they are correctly labeled.
See:  https://iso639-3.sil.org/code_tables/639/data/ for language codes.
"""

import errno
import os
import re
import string
import subprocess
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from random import choices
from typing import Any, Dict, List, Optional, Tuple

import ffmpeg
import orjson
from loguru import logger
from pathvalidate import ValidationError
from PIL import Image

from namer.videophash.videophashstash import StashVideoPerceptualHash


@dataclass(init=False, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class FFProbeStream:
    index: int = -1  # stream number
    codec_name: str = 'unknown'  # "mp3", "h264", "hvec", "png"
    codec_type: str = ''  # "audio" or "video"
    disposition_default: bool = False  # default stream of this type
    disposition_attached_pic: bool = False  # is the "video" stream an attached picture.
    duration: float = -1  # seconds
    bit_rate: int = -1  # bitrate of the track
    # audio
    sample_rate: int = -1  # Hz
    tags_language: Optional[str] = None  # 3 letters representing language of track (only matters for audio)
    # video only
    width: Optional[int] = None
    height: Optional[int] = None  # 720 1080 2160
    avg_frame_rate: Optional[float] = None  # average frames per second
    pix_fmt: Optional[str] = None  # "yuv420p", "yuv420p10le", ...

    def __str__(self) -> str:
        data = self.to_dict()

        return orjson.dumps(data, option=orjson.OPT_INDENT_2).decode('UTF-8')

    def to_dict(self) -> dict:
        data = {
            'codec_name': self.codec_name,
            'width': self.width,
            'height': self.height,
            'codec_type': self.codec_type,
            'framerate': self.avg_frame_rate,
            'duration': self.duration,
            'disposition_default': self.disposition_default,
        }

        return data

    def is_audio(self) -> bool:
        return self.codec_type == 'audio'

    def is_video(self) -> bool:
        return self.codec_type == 'video' and not self.disposition_attached_pic


@dataclass(init=False, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class FFProbeFormat:
    duration: float = -1
    size: int = -1
    bit_rate: int = -1
    tags: Dict[str, str]

    def __init__(self):
        self.tags = {}


@dataclass(init=False, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class FFProbeResults:
    __results: List[FFProbeStream]
    __format: FFProbeFormat

    def __init__(self, data: List[FFProbeStream], probe_format: FFProbeFormat):
        self.__results = data
        self.__format = probe_format

    def get_default_video_stream(self) -> Optional[FFProbeStream]:
        """
        The stream marked default, else the first video stream: avi, mpeg-ts, flv, wmv and many mkv mark no stream
        as default, and their resolution and codec used to be unknown.
        """
        videos = [result for result in self.__results if result.is_video()]
        return next((video for video in videos if video.disposition_default), videos[0] if videos else None)

    def get_default_audio_stream(self) -> Optional[FFProbeStream]:
        audios = [result for result in self.__results if result.is_audio()]
        return next((audio for audio in audios if audio.disposition_default), audios[0] if audios else None)

    def get_audio_stream_position(self, stream: FFProbeStream) -> int:
        """
        Position of the stream among the audio streams, as ffmpeg's 'a:N' stream specifiers count them.
        """
        audios = [result for result in self.__results if result.is_audio()]
        return audios.index(stream) if stream in audios else -1

    def get_audio_stream(self, language_code: str) -> Optional[FFProbeStream]:
        for result in self.__results:
            if result.is_audio() and result.tags_language == language_code:
                return result

        return None

    def get_all_streams(self) -> List[FFProbeStream]:
        return self.__results

    def get_format(self) -> FFProbeFormat:
        return self.__format

    def get_resolution(self) -> Optional[int]:
        stream = self.get_default_video_stream()
        if stream:
            return stream.height if stream.height else 0

        return None


# h264 in 4:2:0 needs an even width and height: cuts off the odd pixel column or row, if there is one
EVEN_SIZE_FILTER = 'crop=trunc(iw/2)*2:trunc(ih/2)*2:0:0'

# how ffmpeg reports that the disk or network share failed, it ends with success (0) all the same
_READ_ERRORS = tuple(os.strerror(code) for code in (errno.EIO, errno.ESTALE, errno.ETIMEDOUT, errno.ENOTCONN, errno.ECONNRESET))

# containers of the mp4 family: they take text subtitles only as mov_text, and no attachments or data streams
_MP4_FAMILY = {'.mp4', '.m4v', '.mov', '.3gp'}


# hevc in mp4 is labeled 'hev1' by ffmpeg, which Safari, iPhones and Apple TV do not play. Only the label differs.
HEVC_TAG = 'hvc1'


def _convert_attempts(output: Path, probe: Optional[FFProbeResults] = None) -> List[List[str]]:
    if output.suffix.lower() in _MP4_FAMILY:
        videos = [stream for stream in probe.get_all_streams() if stream.codec_type == 'video'] if probe else []
        movies = [stream for stream in videos if stream.is_video()]

        def label(mapped: List[FFProbeStream]) -> List[str]:
            return [arg for position, stream in enumerate(mapped) if stream.is_video() and stream.codec_name == 'hevc' for arg in (f'-tag:v:{position}', HEVC_TAG)]

        return [
            ['-map', '0', '-map', '-0:d', '-map', '-0:t', '-c', 'copy', '-c:s', 'mov_text', *label(videos)],
            ['-map', '0:v', '-map', '0:a?', '-c', 'copy', *label(videos)],
            ['-map', '0:V', '-map', '0:a?', '-c:v', 'copy', '-c:a', 'aac', *label(movies)],
            # the container can not hold the video codec (flv1, vp6, wmv, msmpeg4, ...): re-encode, slow but it plays
            ['-map', '0:V', '-map', '0:a?', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-vf', EVEN_SIZE_FILTER, '-pix_fmt', 'yuv420p', '-c:a', 'aac'],
        ]

    if output.suffix.lower() == '.webm':
        reencode = ['-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '8', '-crf', '30', '-b:v', '0', '-c:a', 'libopus']
    else:
        reencode = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-vf', EVEN_SIZE_FILTER, '-pix_fmt', 'yuv420p', '-c:a', 'aac']

    return [
        ['-map', '0', '-c', 'copy'],
        ['-map', '0:v', '-map', '0:a?', '-map', '0:s?', '-c', 'copy'],
        ['-map', '0:V', '-map', '0:a?', '-c', 'copy'],
        # the container can not hold the codec (real video in mkv, h264 in webm, ...): re-encode
        ['-map', '0:V', '-map', '0:a?', *reencode],
    ]


def _has_read_error(stderr: str) -> bool:
    return any(line.rstrip().endswith(f': {message}') for line in stderr.splitlines() for message in _READ_ERRORS)


def _temp_file_beside(file: Path) -> Path:
    random = ''.join(choices(population=string.ascii_uppercase + string.digits, k=10))
    return file.parent / f'{file.stem}_{random}{file.suffix}'


def _to_int(value: Any, default: int = -1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float = -1) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _frame_rate(value: Any) -> Optional[float]:
    numer, _, denom = str(value or '').partition('/')
    numer_value, denom_value = _to_float(numer, 0), _to_float(denom or 1, 0)
    return numer_value / denom_value if numer_value and denom_value else None


def _parse_ffprobe_output(ffprobe_out: Dict) -> Optional[FFProbeResults]:
    """
    ffprobe leaves out any value it does not know (or writes 'N/A'), depending on container and codec.
    """
    streams = [stream for stream in ffprobe_out.get('streams', []) if stream.get('codec_type') in ('video', 'audio')]
    if not streams:
        return None

    output: List[FFProbeStream] = []
    for stream in streams:
        ff_stream = FFProbeStream()
        ff_stream.bit_rate = _to_int(stream.get('bit_rate'))
        ff_stream.codec_name = stream.get('codec_name') or 'unknown'
        ff_stream.codec_type = stream['codec_type']
        ff_stream.index = _to_int(stream.get('index'))
        ff_stream.sample_rate = _to_int(stream.get('sample_rate'))
        ff_stream.duration = _to_float(stream.get('duration'))
        ff_stream.height = _to_int(stream.get('height'))
        ff_stream.width = _to_int(stream.get('width'))
        ff_stream.tags_language = (stream.get('tags') or {}).get('language')

        disposition = stream.get('disposition') or {}
        ff_stream.disposition_attached_pic = disposition.get('attached_pic') == 1
        ff_stream.disposition_default = disposition.get('default') == 1
        ff_stream.avg_frame_rate = _frame_rate(stream.get('avg_frame_rate'))
        ff_stream.pix_fmt = stream.get('pix_fmt')

        output.append(ff_stream)

    probe_format = FFProbeFormat()
    format_out = ffprobe_out.get('format') or {}
    probe_format.bit_rate = _to_int(format_out.get('bit_rate'))
    probe_format.duration = _to_float(format_out.get('duration'))
    probe_format.size = _to_int(format_out.get('size'))
    probe_format.tags = format_out.get('tags') or {}

    if probe_format.duration <= 0:
        # some containers (mkv from some muxers, raw streams) only know the duration of their streams
        probe_format.duration = max((stream.duration for stream in output), default=-1)

    return FFProbeResults(output, probe_format)


class FFMpeg:
    __local_dir: Optional[Path] = None
    __ffmpeg_cmd: str = 'ffmpeg'
    __ffprobe_cmd: str = 'ffprobe'

    def __init__(self):
        versions = self.__ffmpeg_version()
        if not versions['ffmpeg'] or not versions['ffprobe']:
            home_path: Path = Path(__file__).parent
            phash_path: Path = home_path / 'tools'
            if not phash_path.is_dir():
                phash_path.mkdir(exist_ok=True, parents=True)

            self.__local_dir = phash_path
            versions = self.__ffmpeg_version(phash_path)
            if not versions['ffmpeg'] or not versions['ffprobe']:
                StashVideoPerceptualHash().install_ffmpeg()

            versions = self.__ffmpeg_version(phash_path)
            if not versions['ffmpeg'] or not versions['ffprobe']:
                raise ValidationError(f'could not find ffmpeg/ffprobe on path, or in tools dir: {self.__local_dir}')

            self.__ffmpeg_cmd = str(phash_path / 'ffmpeg')
            self.__ffprobe_cmd = str(phash_path / 'ffprobe')

    @logger.catch
    def ffprobe(self, file: Path) -> Optional[FFProbeResults]:
        """
        Get the typed results of probing a video stream with ffprobe.
        """
        stat = file.stat()
        return self._ffprobe(file, stat.st_size, stat.st_mtime)

    @lru_cache(maxsize=1024)  # noqa: B019
    def _ffprobe(self, file: Path, file_size: int, file_update: float) -> Optional[FFProbeResults]:
        """
        Get the typed results of probing a video stream with ffprobe.
        """

        logger.info(f'ffprobe file "{file}"')
        ffprobe_out = None
        with suppress(Exception):
            ffprobe_out = ffmpeg.probe(file, self.__ffprobe_cmd)

        if not ffprobe_out:
            return None

        return _parse_ffprobe_output(ffprobe_out)

    def get_audio_stream_for_lang(self, file: Path, language: str) -> int:
        """
        given a mp4 input file and a desired language will return the position of that language among the file's
        audio streams (ffmpeg's 'a:N'). See: https://iso639-3.sil.org/code_tables/639/data/

        Returns -1 if the stream can not be found or is already the default one.
        """

        stream_index = -1
        probe = self.ffprobe(file)
        if probe:
            stream = probe.get_audio_stream(language)
            if stream and not stream.disposition_default:
                stream_index = probe.get_audio_stream_position(stream)

        return stream_index

    def update_audio_stream_if_needed(self, mp4_file: Path, language: Optional[str]) -> bool:
        """
        Returns true if the file had to be edited to have a default audio stream equal to the desired language,
        mostly a concern for apple players (Quicktime/Apple TV/etc.)
        Copies, and potentially updates the default audio stream of a video file.
        """

        stream = self.get_audio_stream_for_lang(mp4_file, language) if language else -1
        if stream < 0:
            return True

        work_file = _temp_file_beside(mp4_file)
        # fmt: off
        args = [
            '-i', str(mp4_file),
            '-map', '0',  # copy all streams
            '-c', 'copy',  # don't re-encode anything.
            '-disposition:a', '0',  # mark all audio streams as not default
            f'-disposition:a:{stream}', 'default',  # mark this audio stream as default
            str(work_file),
        ]
        # fmt: on
        success, stderr = self._run_ffmpeg(args)
        if success:
            work_file.replace(mp4_file)
        else:
            work_file.unlink(missing_ok=True)
            logger.warning('Could not update audio stream for {}', mp4_file)
            if stderr:
                logger.error(stderr)

        return success

    def attempt_fix_corrupt(self, mp4_file: Path) -> bool:
        work_file = _temp_file_beside(mp4_file)
        logger.info('Attempt to fix damaged file: {}', mp4_file)
        success = self.convert(mp4_file, work_file)
        if success:
            work_file.replace(mp4_file)
        return success

    def convert(self, source: Path, output: Path) -> bool:
        """
        Copy the streams of source into the container given by output's extension, without re-encoding the video,
        and delete source if that worked. Tries to keep every stream first, then drops what the container can not
        take (subtitles, data, attachments), and at last converts the audio to aac. Never overwrites an existing output.
        If source could not be read to its end (disk or network error) it is kept.
        """
        if output.exists():
            logger.warning('Will not convert {}, {} exists already', source, output)
            return False

        stderr = ''
        for attempt in _convert_attempts(output, self.ffprobe(source)):
            if 'libx264' in attempt or 'libvpx-vp9' in attempt:
                logger.warning('{} can not be copied into {}, re-encoding the video, this takes a while', source, output.suffix)
            # +genpts: avi, flv and raw mpeg streams often lack timestamps, mp4 and mkv need them
            args = ['-fflags', '+genpts', '-i', str(source), *attempt, str(output)]
            success, stderr = self._run_ffmpeg(args)
            if success and output.is_file() and output.stat().st_size > 0:
                source.unlink()
                return True

            output.unlink(missing_ok=True)
            logger.debug('ffmpeg {} failed for {}: {}', ' '.join(attempt), source, stderr)
            if _has_read_error(stderr):
                break

        logger.warning('Could not convert/clean {} to {}', source, output)
        if stderr:
            logger.error(stderr)

        return False

    def _run_ffmpeg(self, args: List[str]) -> Tuple[bool, str]:
        cmd = [self.__ffmpeg_cmd, '-nostdin', '-hide_banner', '-loglevel', 'error', *args]
        try:
            process = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
        except OSError as error:
            return False, str(error)

        stderr = process.stderr.decode('UTF-8', errors='replace').strip()
        # after a read error ffmpeg finishes the file with what it got so far and returns 0: that must not replace the movie
        return process.returncode == 0 and not _has_read_error(stderr), stderr

    def extract_screenshot(self, file: Path, screenshot_time: float, screenshot_width: int = -1, use_gpu: bool = False) -> Image.Image:
        input_args = {}
        if use_gpu:
            input_args['hwaccel'] = 'auto'
        else:
            # several run at once: as fast as one thread per core, with half the memory for a 4k movie
            input_args['threads'] = 4

        # fmt: off
        out, _ = (
            ffmpeg
            .input(file, ss=screenshot_time, **input_args)
            .filter('scale', screenshot_width, -2)
            .output('pipe:', vframes=1, format='rawvideo', vcodec='bmp')
            .run(quiet=True, capture_stdout=True, cmd=self.__ffmpeg_cmd)
        )
        out = BytesIO(out)
        image = Image.open(out)

        return image

    def ffmpeg_version(self) -> Dict:
        return self.__ffmpeg_version(self.__local_dir)

    def get_ffmpeg_cmd(self) -> str:
        return self.__ffmpeg_cmd

    @staticmethod
    def __ffmpeg_version(local_dir: Optional[Path] = None) -> Dict:
        tools = ['ffmpeg', 'ffprobe']
        re_tools = '|'.join(tools)
        reg = re.compile(rf'({re_tools}) version (?P<version>.*) Copyright')

        versions = {}

        for tool in tools:
            executable = local_dir / tool if local_dir else tool
            # fmt: off
            args = [
                str(executable),
                '-version'
            ]

            process = None
            with suppress(Exception):
                process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)

            matches = None
            if process:
                stdout, _ = process.communicate()

                if stdout:
                    line = stdout.split('\n', 1)[0]
                    matches = reg.search(line)

            versions[tool] = matches.groupdict().get('version') if matches else None

        return versions

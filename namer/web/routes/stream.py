"""
Defines the video streaming route of a Flask webserver for namer.

Streams files from ``config.failed_dir`` to a browser ``<video>`` element.
Natively playable formats are served via ``send_file`` with HTTP Range support,
everything else is remuxed to fragmented MP4 via an ``ffmpeg`` subprocess pipe.
"""

import math
import mimetypes
import subprocess
from pathlib import Path
from typing import AbstractSet, Iterator, List, Optional

from flask import Blueprint, Response, abort, request, send_file, stream_with_context
from loguru import logger

from namer.configuration import NamerConfig
from namer.ffmpeg import EVEN_SIZE_FILTER, HEVC_TAG, FFProbeResults, FFProbeStream


# only answers for streams made by ffmpeg carry it: seconds of the whole movie
DURATION_HEADER = 'X-Video-Duration'

_NATIVE_BROWSER_EXTS = {'.mp4', '.m4v', '.webm'}

# what current browsers decode inside mp4/webm; anything else (mpeg4 part 2/xvid, mpeg2, wmv, flv1, vc1, ...) is re-encoded
_BROWSER_VIDEO_CODECS = {'h264', 'hevc', 'av1', 'vp9', 'vp8'}
_BROWSER_AUDIO_CODECS = {'aac', 'mp3', 'opus'}
# ffmpeg writes neither vp8 nor mp3 below 16 kHz (MPEG 2.5) to mp4, the stream would stay empty
_MP4_VIDEO_CODECS = _BROWSER_VIDEO_CODECS - {'vp8'}
_MP4_MIN_MP3_SAMPLE_RATE = 16000
_WEBM_CODECS = {'vp8', 'vp9', 'av1', 'opus', 'vorbis'}
# browsers decode h264 only as 8 bit 4:2:0 (High 10, 4:2:2 and 4:4:4 stay black)
_H264_BROWSER_PIX_FMTS = {'yuv420p', 'yuvj420p'}


def _browser_decodes(stream: Optional[FFProbeStream], codecs: AbstractSet[str]) -> bool:
    if stream is None or stream.codec_name not in codecs:
        return False

    return stream.codec_name != 'h264' or not stream.pix_fmt or stream.pix_fmt in _H264_BROWSER_PIX_FMTS


# 4k re-encoded as 4k is hardly faster than it plays on 4 cores (31 fps), and 77 Mbit/s: 1080p is enough for a preview
_PREVIEW_SIZE = 1920
_PREVIEW_FILTER = f"scale=w='min({_PREVIEW_SIZE},iw)':h='min({_PREVIEW_SIZE},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2:flags=fast_bilinear"


def _fits_into_mp4(audio: Optional[FFProbeStream]) -> bool:
    if audio is None or audio.codec_name not in _BROWSER_AUDIO_CODECS:
        return False

    return audio.codec_name != 'mp3' or audio.sample_rate <= 0 or audio.sample_rate >= _MP4_MIN_MP3_SAMPLE_RATE


def _codec_args(probe: Optional[FFProbeResults], reencode: AbstractSet[str] = frozenset()) -> List[str]:
    """
    Copy what the browser can decode, re-encode the rest (and the codecs in reencode) as fast as possible. Without a
    probe, the old behaviour.
    """
    video = probe.get_default_video_stream() if probe else None
    audio = probe.get_default_audio_stream() if probe else None

    # the streams looked at are the ones to send, the default is not always the first
    video_map = f'0:{video.index}' if video and video.index >= 0 else '0:V:0?'
    audio_map = f'0:{audio.index}' if audio and audio.index >= 0 else '0:a:0?'
    args = ['-map', video_map, '-map', audio_map, '-sn', '-dn']
    if video is None or _browser_decodes(video, _MP4_VIDEO_CODECS - reencode):
        args += ['-c:v', 'copy']
        if video and video.codec_name == 'hevc':
            args += ['-tag:v', HEVC_TAG]
    else:
        large = max(video.width or 0, video.height or 0) > _PREVIEW_SIZE
        args += ['-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency', '-crf', '23', '-vf', _PREVIEW_FILTER if large else EVEN_SIZE_FILTER, '-pix_fmt', 'yuv420p']

    if audio and _fits_into_mp4(audio):
        args += ['-c:a', 'copy']
        if audio.codec_name == 'aac':
            # aac from mpeg-ts comes as adts, fragmented mp4 on a pipe takes it only converted (no-op for other aac)
            args += ['-bsf:a', 'aac_adtstoasc']
    else:
        args += ['-c:a', 'aac', '-ac', '2']

    return args


def _plays_natively(suffix: str, probe: Optional[FFProbeResults], reencode: AbstractSet[str] = frozenset()) -> bool:
    if suffix not in _NATIVE_BROWSER_EXTS:
        return False

    if not probe:
        return True

    allowed = (_WEBM_CODECS if suffix == '.webm' else _BROWSER_VIDEO_CODECS | _BROWSER_AUDIO_CODECS) - reencode
    streams = [stream for stream in (probe.get_default_video_stream(), probe.get_default_audio_stream()) if stream]
    return all(_browser_decodes(stream, allowed) for stream in streams)


def _resolve_requested_file(file_param: str, config: NamerConfig) -> Path:
    """
    Validate the ``file`` query parameter and return an absolute, resolved
    path that is guaranteed to live inside ``config.failed_dir``.

    Rejects absolute paths, backslashes, directory traversal, symlink escapes,
    and non-file targets with an HTTP error.
    """
    if not file_param:
        abort(400)

    # Reject backslashes to avoid Windows-style escapes sneaking past.
    if '\\' in file_param:
        abort(400)

    candidate = Path(file_param)
    if candidate.is_absolute():
        abort(403)

    failed_root = config.failed_dir.resolve()
    try:
        requested = (failed_root / candidate).resolve()
    except (OSError, RuntimeError):
        abort(400)

    # ``resolve()`` follows symlinks; ``is_relative_to`` on the resolved path
    # catches both ``..`` traversal and symlink escapes out of failed_dir.
    if not requested.is_relative_to(failed_root):
        abort(403)

    if not requested.is_file():
        abort(404)

    return requested


def _iter_ffmpeg_output(ffmpeg_cmd: str, source: Path, start_seconds: float = 0.0, probe: Optional[FFProbeResults] = None, reencode: AbstractSet[str] = frozenset()) -> Iterator[bytes]:
    """
    Spawn ffmpeg as a subprocess and yield its stdout bytes as a remuxed
    fragmented MP4 stream. The subprocess is killed deterministically when
    the generator is closed (e.g. client disconnect, modal close, exception).
    """
    args = [
        ffmpeg_cmd,
        '-nostdin',
        '-hide_banner',
        '-loglevel', 'error',
    ]
    if start_seconds > 0:
        # Keyframe-accurate seek placed before ``-i`` for fast input seeking.
        args += ['-ss', f'{start_seconds:.3f}']
    args += [
        '-fflags', '+genpts',
        '-i', str(source),
        *_codec_args(probe, reencode),
        '-f', 'mp4',
        '-movflags', 'frag_keyframe+empty_moov+default_base_moof',
        '-',
    ]

    logger.debug(f'Starting ffmpeg stream for {source.name}')
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(64 * 1024)
            if not chunk:
                break
            yield chunk
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        logger.debug(f'Stopped ffmpeg stream for {source.name}')


def get_routes(config: NamerConfig) -> Blueprint:
    """
    Builds the stream blueprint for flask with passed in context, the NamerConfig.
    """
    blueprint = Blueprint('stream', __name__, url_prefix='/api')

    @blueprint.route('/v1/stream', methods=['GET', 'HEAD'])
    def stream_video() -> Response:
        file_param = request.args.get('file', type=str)
        if file_param is None:
            abort(400)

        requested = _resolve_requested_file(file_param, config)

        suffix = requested.suffix.lower()
        native_container = suffix in _NATIVE_BROWSER_EXTS
        # the player lists the codecs its browser lacks (hevc needs hardware support): it would show a black picture
        reencode = _BROWSER_VIDEO_CODECS.intersection(request.args.get('reencode', default='', type=str).split(','))
        # an mp4 may still hold a codec browsers can not decode (xvid, mpeg2, ...): those go through ffmpeg too
        probe = config.ffmpeg.ffprobe(requested) if native_container and config.ffmpeg else None
        if _plays_natively(suffix, probe, reencode):
            mime, _ = mimetypes.guess_type(requested.name)
            return send_file(
                requested,
                mimetype=mime or 'application/octet-stream',
                conditional=True,
            )

        # Non-native container: remux through ffmpeg.
        # Extension whitelist guards against arbitrary binary input being
        # fed to ffmpeg; only configured namer target extensions are allowed.
        allowed_exts = {f'.{ext.lower().lstrip(".")}' for ext in (config.target_extensions or [])}
        if allowed_exts and suffix not in allowed_exts and not native_container:
            abort(415)

        if probe is None and config.ffmpeg:
            probe = config.ffmpeg.ffprobe(requested)

        # HEAD: answer without launching ffmpeg. Omitting Content-Length
        # makes Safari fall back to progressive download.
        if request.method == 'HEAD':
            response = Response(status=200, mimetype='video/mp4')
            duration = probe.get_format().duration if probe else 0
            if duration > 0:
                # the browser can not seek in a live stream: the player asks for it again with t=<seconds>
                response.headers[DURATION_HEADER] = f'{duration:.3f}'
            return response

        try:
            start_seconds = float(request.args.get('t', default=0.0, type=float) or 0.0)
        except (TypeError, ValueError):
            start_seconds = 0.0

        if not math.isfinite(start_seconds):
            start_seconds = 0.0

        ffmpeg_cmd = config.ffmpeg.get_ffmpeg_cmd() if config.ffmpeg else 'ffmpeg'
        generator = _iter_ffmpeg_output(ffmpeg_cmd, requested, start_seconds, probe, reencode)
        response = Response(stream_with_context(generator), mimetype='video/mp4')
        # Streamed responses must not be compressed; transcoded MP4 is already
        # as small as it will get and gzip would break progressive playback.
        response.headers['Content-Encoding'] = 'identity'
        response.headers['Cache-Control'] = 'no-store'
        return response

    return blueprint

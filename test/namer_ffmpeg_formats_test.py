"""
Tests stream info and container conversion for formats other than mp4.
"""

import errno
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from loguru import logger

from namer.ffmpeg import _MUXERS, FFMpeg, _parse_ffprobe_output
from test import utils


def _make_video(target: Path, *codec_args: str, audio_tracks: int = 1) -> Path:
    inputs = ['-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=25:duration=2']
    maps = ['-map', '0']
    for track in range(audio_tracks):
        inputs += ['-f', 'lavfi', '-i', f'sine=frequency={440 * (track + 1)}:duration=2']
        maps += ['-map', str(track + 1)]
    subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-y', *inputs, *maps, *codec_args, str(target)], check=True)
    return target


class FFProbeParsingTest(unittest.TestCase):
    """
    ffprobe output differs by container: values may be missing or 'N/A'.
    """

    def test_missing_and_unknown_values(self):
        results = _parse_ffprobe_output(
            {
                'streams': [
                    {'index': 0, 'codec_type': 'video', 'width': 640, 'height': 360, 'avg_frame_rate': '0/0', 'bit_rate': 'N/A'},
                    {'index': 1, 'codec_type': 'audio', 'codec_name': 'mp3', 'duration': '12.5'},
                    {'index': 2, 'codec_type': 'data'},
                ],
                'format': {'size': '1000'},
            }
        )
        self.assertIsNotNone(results)
        if results:
            video = results.get_default_video_stream()
            self.assertIsNotNone(video)
            if video:
                self.assertEqual(video.codec_name, 'unknown')
                self.assertEqual(video.bit_rate, -1)
                self.assertIsNone(video.avg_frame_rate)
            self.assertEqual(results.get_resolution(), 360)
            self.assertEqual(len(results.get_all_streams()), 2)
            self.assertEqual(results.get_format().bit_rate, -1)
            self.assertEqual(results.get_format().size, 1000)
            # the format had no duration: the longest stream's is used
            self.assertEqual(results.get_format().duration, 12.5)

    def test_no_default_disposition_falls_back_to_first_stream(self):
        not_default = {'default': 0, 'attached_pic': 0}
        results = _parse_ffprobe_output(
            {
                'streams': [
                    {'index': 0, 'codec_type': 'video', 'codec_name': 'mjpeg', 'height': 600, 'disposition': {'default': 0, 'attached_pic': 1}},
                    {'index': 1, 'codec_type': 'video', 'codec_name': 'mpeg4', 'height': 480, 'disposition': not_default},
                    {'index': 2, 'codec_type': 'audio', 'codec_name': 'mp3', 'disposition': not_default},
                ],
                'format': {'duration': '5'},
            }
        )
        self.assertIsNotNone(results)
        if results:
            self.assertEqual(results.get_resolution(), 480)
            audio = results.get_default_audio_stream()
            self.assertIsNotNone(audio)
            if audio:
                self.assertEqual(audio.codec_name, 'mp3')

    def test_audio_stream_position_counts_audio_streams_only(self):
        disposition = {'default': 0, 'attached_pic': 0}
        results = _parse_ffprobe_output(
            {
                'streams': [
                    {'index': 0, 'codec_type': 'video', 'codec_name': 'h264', 'disposition': {'default': 1, 'attached_pic': 0}},
                    {'index': 1, 'codec_type': 'video', 'codec_name': 'png', 'disposition': {'default': 0, 'attached_pic': 1}},
                    {'index': 2, 'codec_type': 'audio', 'codec_name': 'aac', 'tags': {'language': 'ger'}, 'disposition': {'default': 1, 'attached_pic': 0}},
                    {'index': 3, 'codec_type': 'audio', 'codec_name': 'aac', 'tags': {'language': 'eng'}, 'disposition': disposition},
                ],
            }
        )
        self.assertIsNotNone(results)
        if results:
            eng = results.get_audio_stream('eng')
            self.assertIsNotNone(eng)
            if eng:
                # its global index - 1 would be 2, but ffmpeg's a:N counts audio streams only
                self.assertEqual(results.get_audio_stream_position(eng), 1)


class FFMpegFormatsTest(unittest.TestCase):
    """
    Real files in containers that mark no default stream or can not hold every codec.
    """

    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def test_resolution_of_containers_without_default_streams(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            for name, codec_args in (
                ('clip.avi', ['-c:v', 'mpeg4', '-c:a', 'libmp3lame']),
                ('clip.ts', ['-c:v', 'libx264', '-c:a', 'aac']),
                ('clip.mpg', ['-c:v', 'mpeg2video', '-c:a', 'mp2']),
            ):
                with self.subTest(name):
                    file = _make_video(Path(tmpdir) / name, *codec_args)
                    results = FFMpeg().ffprobe(file)
                    self.assertIsNotNone(results)
                    if results:
                        self.assertEqual(results.get_resolution(), 240)
                        self.assertIsNotNone(results.get_default_audio_stream())

    def test_first_audio_stream_can_become_default(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            file = _make_video(
                Path(tmpdir) / 'clip.mp4',
                '-c:v', 'libx264', '-c:a', 'aac',
                '-metadata:s:a:0', 'language=eng', '-metadata:s:a:1', 'language=ger',
                '-disposition:a:0', '0', '-disposition:a:1', 'default',
                audio_tracks=2,
            )  # fmt: skip
            ffmpeg = FFMpeg()
            self.assertEqual(ffmpeg.get_audio_stream_for_lang(file, 'eng'), 0)
            self.assertTrue(ffmpeg.update_audio_stream_if_needed(file, 'eng'))
            self.assertEqual(ffmpeg.get_audio_stream_for_lang(file, 'eng'), -1)
            results = ffmpeg.ffprobe(file)
            self.assertIsNotNone(results)
            if results:
                default = results.get_default_audio_stream()
                self.assertIsNotNone(default)
                if default:
                    self.assertEqual(default.tags_language, 'eng')
            self.assertEqual([path.name for path in Path(tmpdir).iterdir()], ['clip.mp4'])

    def test_convert_keeps_all_audio_streams(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            source = _make_video(Path(tmpdir) / 'clip.mkv', '-c:v', 'libx264', '-c:a', 'aac', audio_tracks=2)
            output = Path(tmpdir) / 'clip.mp4'
            self.assertTrue(FFMpeg().convert(source, output))
            self.assertFalse(source.exists())
            results = FFMpeg().ffprobe(output)
            self.assertIsNotNone(results)
            if results:
                self.assertEqual(len([stream for stream in results.get_all_streams() if stream.is_audio()]), 2)

    def test_convert_codecs_mp4_can_not_hold(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            source = _make_video(Path(tmpdir) / 'clip.flv', '-c:v', 'flv1', '-c:a', 'libmp3lame', '-ar', '44100')
            output = Path(tmpdir) / 'clip.mp4'
            self.assertTrue(FFMpeg().convert(source, output))
            results = FFMpeg().ffprobe(output)
            self.assertIsNotNone(results)
            if results:
                self.assertEqual(results.get_resolution(), 240)

    def test_convert_reencodes_for_other_containers(self):
        for target, video_codec in (('clip.webm', 'vp9'), ('clip.mkv', 'h264')):
            with self.subTest(target), tempfile.TemporaryDirectory(prefix='test') as tmpdir:
                # neither webm nor mkv takes real video
                source = _make_video(Path(tmpdir) / 'clip.rm', '-c:v', 'rv20', '-c:a', 'ac3')
                output = Path(tmpdir) / target
                self.assertTrue(FFMpeg().convert(source, output))
                self.assertFalse(source.exists())
                results = FFMpeg().ffprobe(output)
                self.assertIsNotNone(results)
                if results:
                    video = results.get_default_video_stream()
                    self.assertIsNotNone(video)
                    if video:
                        self.assertEqual(video.codec_name, video_codec)
                    self.assertIsNotNone(results.get_default_audio_stream())

    def test_pixel_format_is_read(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            file = _make_video(Path(tmpdir) / 'clip.mp4', '-c:v', 'libx264', '-pix_fmt', 'yuv420p10le', '-c:a', 'aac')
            results = FFMpeg().ffprobe(file)
            self.assertIsNotNone(results)
            if results:
                video = results.get_default_video_stream()
                self.assertIsNotNone(video)
                if video:
                    self.assertEqual(video.pix_fmt, 'yuv420p10le')

    def test_convert_odd_frame_size(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            # no version of ffmpeg copies flv1 into mp4 (newer ones do copy ffv1), so it has to be re-encoded
            source = _make_video(Path(tmpdir) / 'odd.flv', '-vf', 'crop=301:201:0:0:exact=1', '-c:v', 'flv1', '-c:a', 'libmp3lame', '-ar', '44100')
            probe = FFMpeg().ffprobe(source)
            self.assertEqual(probe.get_resolution() if probe else None, 201)
            output = source.with_suffix('.mp4')
            self.assertTrue(FFMpeg().convert(source, output))
            probe = FFMpeg().ffprobe(output)
            video = probe.get_default_video_stream() if probe else None
            self.assertIsNotNone(video)
            if video:
                self.assertEqual((video.codec_name, video.width, video.height), ('h264', 300, 200))

    def test_read_error_keeps_the_source(self):
        """
        ffmpeg returns 0 after a read error of the disk, the output then ends in the middle of the movie.
        """

        def fails_to_read(cmd, **_):
            Path(cmd[-1]).write_bytes(b'first part of the movie')
            runs.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stderr=f'[in#0/flv @ 0x55] Error during demuxing: {os.strerror(errno.EIO)}\n'.encode())

        runs: list = []
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            source = Path(tmpdir) / 'movie.flv'
            source.write_bytes(b'the whole movie')
            with patch('namer.ffmpeg.subprocess.run', fails_to_read):
                self.assertFalse(FFMpeg().convert(source, source.with_suffix('.mkv')))
                self.assertFalse(FFMpeg().attempt_fix_corrupt(source))
            self.assertEqual(source.read_bytes(), b'the whole movie')
            self.assertEqual(list(Path(tmpdir).iterdir()), [source])
            # no use in trying the other ways, re-encoding least of all
            self.assertEqual(len(runs), 2)

    def test_container_is_the_one_of_the_extension(self):
        """
        ffmpeg is told the container, it must be the one it chooses by the extension. Only its choice for m4v takes no hevc.
        """
        self.assertEqual(_MUXERS['.m4v'], 'mp4')
        for extension, muxer in _MUXERS.items():
            if extension == '.m4v':
                continue
            with self.subTest(extension):
                about = subprocess.run(['ffmpeg', '-hide_banner', '-h', f'muxer={muxer}'], capture_output=True, text=True, check=True).stdout
                found = re.search(r'Common extensions: (.+)\.', about)
                self.assertIn(extension[1:], found.group(1).split(',') if found else [])

    def test_convert_never_overwrites(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            source = _make_video(Path(tmpdir) / 'clip.mkv', '-c:v', 'libx264', '-c:a', 'aac')
            output = Path(tmpdir) / 'clip.mp4'
            output.write_bytes(b'other movie')
            self.assertFalse(FFMpeg().convert(source, output))
            self.assertTrue(source.exists())
            self.assertEqual(output.read_bytes(), b'other movie')


if __name__ == '__main__':
    unittest.main()

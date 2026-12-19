"""
Real movies through the preview of the web interface and the conversion to mp4: what comes out must hold a picture.
"""

import errno
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import List
from unittest import mock

import orjson
from flask import Flask
from loguru import logger
from PIL import Image

from namer.command import is_interesting_movie
from namer.ffmpeg import FFMpeg
from namer.web.routes.stream import get_routes
from test import utils
from test.utils import sample_config

VP8 = ['-c:v', 'libvpx', '-b:v', '300k', '-cpu-used', '8', '-deadline', 'realtime']
H264 = ['-c:v', 'libx264', '-preset', 'ultrafast']
HEVC = ['-c:v', 'libx265', '-preset', 'ultrafast', '-x265-params', 'log-level=error']


class BrowserFormatsTest(unittest.TestCase):
    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def make(self, name: str, *codecs: str) -> Path:
        movie = self.root / name
        source = ['-f', 'lavfi', '-i', 'testsrc2=size=160x120:rate=25:duration=2', '-f', 'lavfi', '-i', 'sine=duration=2']
        made = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *source, '-pix_fmt', 'yuv420p', *codecs, str(movie)], capture_output=True, text=True, check=False)
        if made.returncode:
            self.skipTest(f'this ffmpeg can not make {name}: {made.stderr.strip()[-200:]}')
        return movie

    def streams(self, movie: Path) -> List[dict]:
        args = ['ffprobe', '-v', 'error', '-count_frames', '-show_entries', 'stream=codec_type,codec_name,codec_tag_string,sample_rate,nb_read_frames', '-of', 'json', str(movie)]
        return orjson.loads(subprocess.run(args, capture_output=True, check=True).stdout)['streams']

    def preview(self, movie: Path) -> List[dict]:
        config = sample_config()
        config.failed_dir = self.root
        config.target_extensions = ['mp4', 'mkv']
        app = Flask(__name__)
        app.register_blueprint(get_routes(config))
        answer = app.test_client().get('/api/v1/stream', query_string={'file': movie.name})
        self.assertEqual(answer.status_code, 200)
        self.assertGreater(len(answer.data), 0)
        shown = self.root / 'shown.mp4'
        shown.write_bytes(answer.data)
        return self.streams(shown)

    def test_preview_of_vp8_outside_of_webm(self):
        """
        ffmpeg does not write vp8 to mp4
        """
        video, audio = self.preview(self.make('movie.mkv', *VP8, '-c:a', 'aac'))
        self.assertEqual(video['codec_name'], 'h264')
        self.assertGreaterEqual(int(video['nb_read_frames']), 49)
        self.assertEqual(audio['codec_name'], 'aac')

    def test_preview_of_mp3_with_a_low_sample_rate(self):
        """
        ffmpeg does not write mp3 below 16 kHz to mp4
        """
        for rate, codec in (('11025', 'aac'), ('22050', 'mp3')):
            with self.subTest(rate):
                video, audio = self.preview(self.make(f'movie{rate}.mkv', *H264, '-c:a', 'libmp3lame', '-ar', rate))
                self.assertGreaterEqual(int(video['nb_read_frames']), 49)
                self.assertEqual(audio['codec_name'], codec)

    def test_preview_takes_the_default_sound(self):
        """
        The codec of the default track decides what to do, so that track has to be the one sent.
        """
        tracks = ['-map', '0:v', '-map', '1:a', '-map', '1:a', '-disposition:a:0', '0', '-disposition:a:1', 'default']
        for first, default in (('ac3', 'aac'), ('aac', 'ac3')):
            with self.subTest(f'{first}, default {default}'):
                movie = self.make(f'{first}.mkv', *tracks, *H264, '-c:a:0', first, '-ar:a:0', '48000', '-c:a:1', default, '-ar:a:1', '32000')
                video, audio = self.preview(movie)
                self.assertGreaterEqual(int(video['nb_read_frames']), 49)
                self.assertEqual((audio['codec_name'], audio['sample_rate']), ('aac', '32000'))

    def test_preview_of_hevc_is_labeled_for_safari(self):
        video = self.preview(self.make('movie.mkv', *HEVC, '-c:a', 'aac'))[0]
        self.assertEqual((video['codec_name'], video['codec_tag_string']), ('hevc', 'hvc1'))

    def test_converted_hevc_is_labeled_for_apple(self):
        output = self.root / 'movie.mp4'
        self.assertTrue(FFMpeg().convert(self.make('movie.mkv', *HEVC, '-c:a', 'aac'), output))
        video = self.streams(output)[0]
        self.assertEqual((video['codec_name'], video['codec_tag_string']), ('hevc', 'hvc1'))

    def test_converted_hevc_keeps_its_cover(self):
        plain = self.make('plain.mkv', *HEVC, '-c:a', 'aac')
        cover, movie, output = self.root / 'cover.jpg', self.root / 'movie.mkv', self.root / 'movie.mp4'
        Image.new('RGB', (60, 90), 'red').save(cover)
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(plain), '-c', 'copy', '-attach', str(cover), '-metadata:s:t', 'mimetype=image/jpeg', str(movie)], check=True)
        self.assertTrue(FFMpeg().convert(movie, output))
        self.assertEqual([(stream['codec_name'], stream['codec_tag_string']) for stream in self.streams(output) if stream['codec_type'] == 'video'][0], ('hevc', 'hvc1'))
        self.assertEqual([stream['codec_name'] for stream in self.streams(output)], ['hevc', 'aac', 'mjpeg'])

    def test_rare_extensions_are_found_and_converted(self):
        config = sample_config()
        config.min_file_size = 0
        mpeg2, ac3 = ['-c:v', 'mpeg2video'], ['-c:a', 'ac3']
        for extension, codecs in (
            ('3g2', [*H264, '-c:a', 'aac']),
            ('qt', [*H264, '-c:a', 'aac', '-f', 'mov']),
            ('mk3d', [*H264, '-c:a', 'aac', '-f', 'matroska']),
            ('ogm', ['-c:v', 'libtheora', '-c:a', 'libvorbis', '-f', 'ogg']),
            ('mpe', [*mpeg2, '-c:a', 'mp2', '-f', 'mpeg']),
            ('m2t', [*H264, '-c:a', 'aac', '-f', 'mpegts']),
            ('tp', [*mpeg2, *ac3, '-f', 'mpegts']),
            ('trp', [*mpeg2, *ac3, '-f', 'mpegts']),
            ('mxf', [*mpeg2, '-c:a', 'pcm_s16le', '-ar', '48000']),
            ('wtv', [*mpeg2, *ac3]),
            ('dv', ['-s', '720x576', '-c:v', 'dvvideo', '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2']),
        ):
            with self.subTest(extension):
                movie, output = self.make(f'movie.{extension}', *codecs), self.root / f'{extension}.mp4'
                self.assertTrue(is_interesting_movie(movie, config))
                self.assertTrue(FFMpeg().convert(movie, output))
                # mxf and dv carry a time code, which mp4 keeps as a track of its own
                video, audio = [stream for stream in self.streams(output) if stream['codec_type'] != 'data']
                self.assertGreaterEqual(int(video['nb_read_frames']), 49)
                self.assertEqual((video['codec_type'], audio['codec_type']), ('video', 'audio'))

    def test_full_disk_is_no_reason_to_reencode(self):
        """
        The copy did not fit, the smaller re-encoded movie did: it replaced the original.
        """
        for code in (errno.ENOSPC, errno.EROFS):
            for message in ('Error writing trailer: {}', '[out#0/mp4 @ 0x5] Error closing file: {}', 'av_interleaved_write_frame(): {}\nConversion failed!'):
                with self.subTest(message.format(os.strerror(code))):
                    movie, output = self.root / 'movie.mkv', self.root / 'movie.mp4'
                    movie.write_bytes(b'x')
                    ffmpeg = FFMpeg()
                    with mock.patch.object(ffmpeg, 'ffprobe', return_value=None), mock.patch.object(ffmpeg, '_run_ffmpeg', return_value=(False, message.format(os.strerror(code)))) as run:
                        self.assertFalse(ffmpeg.convert(movie, output))
                    run.assert_called_once()
                    self.assertTrue(movie.exists())
                    self.assertFalse(output.exists())

    def test_converted_h264_is_still_copied(self):
        output = self.root / 'movie.mp4'
        self.assertTrue(FFMpeg().convert(self.make('movie.mkv', *H264, '-c:a', 'aac'), output))
        self.assertEqual([stream['codec_tag_string'] for stream in self.streams(output)], ['avc1', 'mp4a'])


if __name__ == '__main__':
    unittest.main()

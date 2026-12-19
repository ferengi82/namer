"""
A movie tagged before carries its poster as a video stream, often the first one: the phash is that of the movie.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from loguru import logger
from mutagen.mp4 import MP4, MP4Cover

from namer import metadataapi
from namer.comparison_results import HashType, LookedUpFileInfo, SceneHash
from namer.ffmpeg import FFMpeg
from namer.videophash.videophash import VideoPerceptualHash, default_workers
from namer.videophash.videophashstash import StashVideoPerceptualHash
from test import utils
from test.utils import sample_config


def _ffmpeg(*args):
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', *map(str, args)], check=True)


class PhashCoverTest(unittest.TestCase):
    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.plain = self.root / 'plain.mp4'
        _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=640x360:r=25:d=30', '-f', 'lavfi', '-i', 'sine=d=30', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', self.plain)
        self.poster = self.root / 'poster.png'
        _ffmpeg('-f', 'lavfi', '-i', 'mandelbrot=s=800x1200', '-frames:v', '1', self.poster)

    def test_poster_is_not_the_movie(self):
        expected = VideoPerceptualHash(FFMpeg()).get_hashes(self.plain)
        self.assertIsNotNone(expected)
        self.assertEqual(str(expected.phash), str(StashVideoPerceptualHash().get_hashes(self.plain).phash))
        for first in (True, False):
            with self.subTest(poster_first=first):
                # mutagen puts the tags in front of the tracks if the file has none yet, those of ffmpeg are at the end
                movie = self.root / f'tagged_{first}.mp4'
                data = self.plain.read_bytes()
                self.assertEqual(data.count(b'udta'), 1)
                movie.write_bytes(data.replace(b'udta', b'free') if first else data)
                video = MP4(movie)
                video['covr'] = [MP4Cover(self.poster.read_bytes(), MP4Cover.FORMAT_PNG)]
                video.save()
                kinds = [stream.codec_name for stream in FFMpeg().ffprobe(movie).get_all_streams() if stream.codec_type == 'video']
                self.assertEqual(kinds, ['png', 'h264'] if first else ['h264', 'png'])
                found = VideoPerceptualHash(FFMpeg()).get_hashes(movie)
                self.assertEqual(str(found.phash) if found else None, str(expected.phash))

    def test_number_of_processes(self):
        for cores, width, height, expected in ((4, 1920, 1080, 4), (32, 1920, 1080, 16), (32, 3840, 2160, 16), (32, 4096, 2160, 16), (32, 7680, 3840, 8), (4, 7680, 3840, 4)):
            with self.subTest(cores=cores, width=width), mock.patch('namer.videophash.videophash._cores', return_value=cores):
                self.assertEqual(default_workers(width, height), expected)

    def test_hash_of_a_short_movie_is_not_sent(self):
        """
        ThePornDB refuses them: 'The duration field must be at least 180.'
        """
        info = LookedUpFileInfo()
        info.uuid = 'scenes/1'
        answer = mock.Mock(ok=True, text='{}')
        with mock.patch.object(metadataapi.Http, 'request', return_value=answer) as request:
            for duration in (30, 179):
                metadataapi.share_hash(info, SceneHash('8001020304050607', HashType.PHASH, duration), sample_config())
            request.assert_not_called()
            metadataapi.share_hash(info, SceneHash('8001020304050607', HashType.PHASH, 180), sample_config())
            request.assert_called_once()


if __name__ == '__main__':
    unittest.main()

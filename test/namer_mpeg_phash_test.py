"""
In mpeg containers (mpg, vob, ts) ffmpeg lands on the key picture after the one asked for: the phash is of other pictures
than the one of the same movie as mp4.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import namer.namer
from namer.ffmpeg import FFMpeg
from namer.namer import search_movie
from namer.videophash import return_perceptual_hash
from namer.videophash.videophash import VideoPerceptualHash
from test.utils import sample_config


def _ffmpeg(*args):
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', *map(str, args)], check=True, capture_output=True)


class MpegPhashTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp_dir.cleanup)
        cls.dir = Path(cls.temp_dir.name)
        cls.movie = cls.dir / 'movie.mp4'
        # each second looks different, a key picture every 4 seconds
        _ffmpeg('-f', 'lavfi', '-i', 'mandelbrot=s=320x240:r=10:end_scale=0.0001', '-t', 60, '-c:v', 'mpeg2video', '-r', 25, '-g', 100, '-bf', 2, '-b:v', '2M', cls.movie)
        for name in ('movie.ts', 'movie.mpg'):
            _ffmpeg('-i', cls.movie, '-c', 'copy', cls.dir / name)

    def phash(self, name: str, **kwargs):
        return VideoPerceptualHash(FFMpeg()).get_hashes(self.dir / name, **kwargs)

    def test_the_pictures_asked_for(self):
        expected = self.phash('movie.mp4')
        self.assertEqual(str(self.phash('movie.mp4', exact=True).phash), str(expected.phash))
        for name in ('movie.ts', 'movie.mpg'):
            with self.subTest(name):
                normal, exact = self.phash(name), self.phash(name, exact=True)
                self.assertLessEqual(exact.phash - expected.phash, 2)
                self.assertEqual(exact.duration, int(FFMpeg().ffprobe(self.dir / name).get_format().duration))
                if normal:
                    self.assertGreater(normal.phash - expected.phash, exact.phash - expected.phash)

    def test_key_pictures_far_apart(self):
        # no key picture after the last one asked for: there was no phash at all
        _ffmpeg('-i', self.movie, '-c:v', 'mpeg2video', '-g', 250, '-sc_threshold', 1000000000, '-t', 20, self.dir / 'far.ts')
        _ffmpeg('-i', self.dir / 'far.ts', '-c', 'copy', self.dir / 'far.mp4')
        self.assertIsNone(self.phash('far.ts'))
        self.assertLessEqual(self.phash('far.ts', exact=True).phash - self.phash('far.mp4').phash, 2)


class SecondSearchTest(unittest.TestCase):
    def search(self, name: str, matching: str, normal='a' * 16, exact='b' * 16):
        """searches for a movie whose scene has the phash matching; returns what was searched for, and the result"""
        config = sample_config()
        config.search_phash, config.use_database = True, False
        command = SimpleNamespace(config=config, target_movie_file=Path(name), parsed_file=SimpleNamespace(hashes=None))
        searched = []

        def match(_parsed, _config, phash=None):
            searched.append(phash and str(phash.phash))
            found = phash is not None and str(phash.phash) == matching
            return SimpleNamespace(phash=phash and str(phash.phash), get_match=lambda: found or None)

        as_hash = lambda value: value and return_perceptual_hash(100, value, 'c' * 16)  # noqa: E731
        config.vph_alt = mock.Mock()
        config.vph_alt.get_hashes.return_value = as_hash(exact)
        with mock.patch.object(namer.namer, 'match', match), mock.patch.object(namer.namer, 'calculate_phash', return_value=as_hash(normal)):
            results, phash = search_movie(command)
        hashes = command.parsed_file.hashes
        return searched, results.phash, phash and str(phash.phash), hashes and str(hashes.phash)

    def test_searched_again_with_the_exact_one(self):
        # the phash that is sent to ThePornDB stays the one others get for this file
        self.assertEqual(self.search('movie.MPG', 'b' * 16), (['a' * 16, 'b' * 16], 'b' * 16, 'a' * 16, 'b' * 16))

    def test_without_a_match_all_stays_as_it_was(self):
        self.assertEqual(self.search('movie.ts', 'none'), (['a' * 16, 'b' * 16], 'a' * 16, 'a' * 16, 'a' * 16))

    def test_the_only_one(self):
        self.assertEqual(self.search('movie.ts', 'none', normal=None), ([None, 'b' * 16], 'b' * 16, 'b' * 16, 'b' * 16))

    def test_no_second_search(self):
        for name, matching, exact in (('movie.mp4', 'none', 'b' * 16), ('movie.ts', 'a' * 16, 'b' * 16), ('movie.ts', 'none', 'a' * 16), ('movie.ts', 'none', None)):
            with self.subTest(name=name, matching=matching, exact=exact):
                self.assertEqual(self.search(name, matching, exact=exact), (['a' * 16], 'a' * 16, 'a' * 16, 'a' * 16))


if __name__ == '__main__':
    unittest.main()

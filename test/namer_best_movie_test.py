"""
Which of several copies of one scene is kept (the others are deleted with preserve_duplicates off).
"""

import tempfile
import unittest
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

from namer.command import better_movie, selected_best_movie
from namer.ffmpeg import _parse_ffprobe_output
from test.utils import sample_config


def _probe(height: int, codec: str, stream_duration=None, format_duration='100', width=1920):
    stream = {'index': 0, 'codec_type': 'video', 'codec_name': codec, 'height': height, 'width': width, 'disposition': {'default': 1, 'attached_pic': 0}}
    if stream_duration is not None:
        stream['duration'] = stream_duration
    return _parse_ffprobe_output({'streams': [stream], 'format': {'duration': format_duration}})


class BestMovieTest(unittest.TestCase):
    def test_milliseconds_do_not_beat_resolution(self):
        self.assertTrue(better_movie((2302.016, 2160, 0), (2302.04, 1080, 0)))
        self.assertFalse(better_movie((2302.04, 1080, 0), (2302.016, 2160, 0)))

    def test_clearly_longer_copy_wins(self):
        # the shorter one is cut off
        self.assertTrue(better_movie((2302.0, 720, 0), (1800.0, 2160, 0)))

    def test_codec_decides_at_same_resolution(self):
        self.assertTrue(better_movie((100.0, 720, 2), (100.5, 720, 1)))
        self.assertFalse(better_movie((100.0, 720, 1), (100.0, 720, 1)))

    def test_selection_uses_container_duration_when_streams_have_none(self):
        config = sample_config()
        config.max_desired_resolutions = -1
        probes = {
            'hd.mp4': _probe(1080, 'h264', stream_duration='100.04'),
            'uhd.mkv': _probe(2160, 'hevc', format_duration='100.0'),
        }
        with patch.object(type(config.ffmpeg), 'ffprobe', side_effect=lambda file: probes[file.name]):
            self.assertEqual(selected_best_movie(['hd.mp4', 'uhd.mkv'], config), Path('uhd.mkv'))
            self.assertEqual(selected_best_movie(['uhd.mkv', 'hd.mp4'], config), Path('uhd.mkv'))

    def test_resolution_limit_in_any_order(self):
        config = sample_config()
        probes = {'uhd.mp4': _probe(2160, 'hevc'), 'hd.mp4': _probe(1080, 'h264'), 'sd.mp4': _probe(480, 'h264')}
        with patch.object(type(config.ffmpeg), 'ffprobe', side_effect=lambda file: probes[file.name]):
            # too large ones stay only if there is nothing else
            for limit, best in ((-1, 'uhd.mp4'), (2160, 'uhd.mp4'), (1080, 'hd.mp4'), (720, 'sd.mp4'), (360, 'uhd.mp4')):
                config.max_desired_resolutions = limit
                for movies in permutations(probes):
                    with self.subTest(limit=limit, movies=movies):
                        self.assertEqual(selected_best_movie(list(movies), config), Path(best))

    def test_small_enough_but_not_whole(self):
        config = sample_config()
        config.max_desired_resolutions = 1080
        probes = {'whole.mp4': _probe(2160, 'hevc'), 'cut.mp4': _probe(1080, 'h264', format_duration='20'), 'damaged.mp4': None}
        with patch.object(type(config.ffmpeg), 'ffprobe', side_effect=lambda file: probes[file.name]):
            for movies in permutations(probes):
                with self.subTest(movies=movies):
                    self.assertEqual(selected_best_movie(list(movies), config), Path('whole.mp4'))


class LargerCopyTest(unittest.TestCase):
    """Of two 480p copies in h264 the one of 371 MB was kept, the one of 701 MB deleted"""

    def best(self, *copies):
        """Each copy is its size and what ffprobe says. Returns the size of the one kept, the first one was there before"""
        config = sample_config()
        config.max_desired_resolutions = -1
        config.desired_codec = ['av1', 'hevc', 'h264']
        with tempfile.TemporaryDirectory() as tmpdir:
            probes = {}
            for number, (size, probe) in enumerate(copies):
                movie = Path(tmpdir) / f'{number}.mp4'
                movie.write_bytes(b'0' * size)
                probes[movie.name] = probe
            with patch.object(type(config.ffmpeg), 'ffprobe', side_effect=lambda file: probes[file.name]):
                return selected_best_movie([str(Path(tmpdir) / name) for name in probes], config).stat().st_size

    def test_larger_one_of_the_same_kind(self):
        same = _probe(480, 'h264')
        self.assertEqual(self.best((371, same), (701, same)), 701)
        self.assertEqual(self.best((701, same), (371, same)), 701)
        for sizes in permutations((371, 500, 701)):
            self.assertEqual(self.best(*((size, same) for size in sizes)), 701)

    def test_about_the_same_size(self):
        # the tags and the poster make a difference as well: the one that was there stays
        same = _probe(480, 'h264')
        self.assertEqual(self.best((1000, same), (1090, same)), 1000)
        self.assertEqual(self.best((1090, same), (1000, same)), 1090)

    def test_codec_resolution_and_runtime_go_first(self):
        small = 100, _probe(1080, 'hevc')
        for other in (_probe(1080, 'h264'), _probe(720, 'hevc'), _probe(1080, 'hevc', format_duration='90'), _probe(1080, 'mpeg4')):
            self.assertEqual(self.best(small, (900, other)), 100)
            self.assertEqual(self.best((900, other), small), 100)

    def test_not_of_the_same_kind(self):
        # both codecs are not among the desired ones, the sizes tell nothing
        self.assertEqual(self.best((100, _probe(1080, 'vp9')), (900, _probe(1080, 'mpeg2video'))), 100)
        self.assertEqual(self.best((100, _probe(480, 'h264', width=854)), (900, _probe(480, 'h264', width=640))), 100)

    def test_unreadable_one_never_wins(self):
        self.assertEqual(self.best((100, _probe(480, 'h264')), (900, None)), 100)


if __name__ == '__main__':
    unittest.main()

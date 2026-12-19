"""
Which of several copies of one scene is kept (the others are deleted with preserve_duplicates off).
"""

import unittest
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

from namer.command import better_movie, selected_best_movie
from namer.ffmpeg import _parse_ffprobe_output
from test.utils import sample_config


def _probe(height: int, codec: str, stream_duration=None, format_duration='100'):
    stream = {'index': 0, 'codec_type': 'video', 'codec_name': codec, 'height': height, 'disposition': {'default': 1, 'attached_pic': 0}}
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


if __name__ == '__main__':
    unittest.main()

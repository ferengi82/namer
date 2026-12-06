import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from namer.command import write_log_file
from namer.comparison_results import ComparisonResults
from namer.web import actions
from test.utils import sample_config


class FailedPageTest(unittest.TestCase):
    def test_each_log_is_decoded_once_until_it_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            config = sample_config()
            config.failed_dir = Path(folder)
            config.min_file_size = 0
            config.write_namer_failed_log = True
            config.add_columns_from_log = True
            movie = config.failed_dir / 'Site - 2022-01-01 - Title.mp4'
            shutil.copy(Path(__file__).parent / 'Big_Buck_Bunny_360_10s_2MB_h264.mp4', movie)
            log = write_log_file(movie, ComparisonResults([], None), config)
            decode = mock.Mock(wraps=actions._read_failed_log_file)
            probe = mock.Mock(wraps=config.ffmpeg.ffprobe)
            with mock.patch.object(actions, '_read_failed_log_file', decode), mock.patch.object(config.ffmpeg, 'ffprobe', probe):
                first = actions.get_failed_files(config)
                second = actions.get_failed_files(config)
                self.assertEqual(first, second)
                self.assertEqual(first[0]['duration'], 10)
                self.assertEqual(decode.call_count, 1)
                self.assertEqual(probe.call_count, 1)

                later = time.time() + 5
                os.utime(log, (later, later))
                actions.get_failed_files(config)
                self.assertEqual(decode.call_count, 2)

                movie.unlink()
                self.assertEqual(actions.get_failed_files(config), [])
                self.assertNotIn(log, actions._summaries)
                self.assertNotIn(movie, actions._durations)

    def test_a_damaged_log_does_not_take_down_the_page(self):
        with tempfile.TemporaryDirectory() as folder:
            config = sample_config()
            config.failed_dir = Path(folder)
            config.min_file_size = 0
            config.write_namer_failed_log = True
            config.add_columns_from_log = True
            movie = config.failed_dir / 'Site - 2022-01-01 - Title.mp4'
            shutil.copy(Path(__file__).parent / 'Big_Buck_Bunny_360_10s_2MB_h264.mp4', movie)
            log = write_log_file(movie, ComparisonResults([], None), config)
            log.write_bytes(log.read_bytes()[:20])
            files = actions.get_failed_files(config)
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0]['percentage'], 0.0)

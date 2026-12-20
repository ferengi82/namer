import gzip
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy

from namer.command import write_log_file
from namer.comparison_results import ComparisonResult, ComparisonResults, HashType, LookedUpFileInfo, SceneHash
from namer.fileinfo import FileInfo, parse_file_name
from namer.videophash import return_perceptual_hash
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
            decode = mock.Mock(wraps=actions._read_summary)
            probe = mock.Mock(wraps=config.ffmpeg.ffprobe)
            with mock.patch.object(actions, '_read_summary', decode), mock.patch.object(config.ffmpeg, 'ffprobe', probe):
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

    def _summaries_of(self, folder: str, results, fileinfo, change=None):
        """the summary as the failed page gets it, the one of the whole log, and whether the whole log was decoded"""
        config = sample_config()
        log = write_log_file(Path(folder) / 'movie.mp4', ComparisonResults(results, fileinfo), config)
        if change:
            log.write_bytes(gzip.compress(change(gzip.decompress(log.read_bytes()))))
        whole = actions._summary_from_results(actions._decode_failed_log_file(log))
        with mock.patch.object(actions, '_decode_failed_log_file', wraps=actions._decode_failed_log_file) as decode:
            return actions._read_summary(log), whole, decode.called

    @staticmethod
    def _result(fileinfo, name_match, distance, duration):
        scene = LookedUpFileInfo()
        scene.duration, scene.original_query, scene.original_response = duration, None, None
        scene.hashes = [SceneHash('c' * 16, HashType.PHASH, duration)]
        return ComparisonResult('Name', name_match, True, False, fileinfo, scene, distance, None)

    def test_the_values_are_read_without_building_the_whole_log(self):
        fileinfo = FileInfo()
        fileinfo.name = 'Name'
        for phash in ('0123456789abcdef', 'ffffffffffffffff', '0000000000000001', None):
            fileinfo.hashes = return_perceptual_hash(558, phash, 'd099e6d140d896b4') if phash else None
            for rows in ([], [(80.0, None, 560)], [(95.5, numpy.int64(2), None), (40.0, numpy.int64(30), 100), (99.0, None, 7)], [(0.0, 0, 1)]):
                with self.subTest(phash=phash, rows=rows), tempfile.TemporaryDirectory() as folder:
                    summary, whole, decoded = self._summaries_of(folder, [self._result(fileinfo, *row) for row in rows], fileinfo)
                    self.assertEqual(summary, whole)
                    self.assertEqual(summary[1], phash or '')
                    self.assertFalse(decoded)

    def test_unknown_logs_are_decoded_as_a_whole(self):
        fileinfo, other = FileInfo(), FileInfo()
        fileinfo.hashes = return_perceptual_hash(558, '0123456789abcdef', 'd099e6d140d896b4')
        other.hashes = return_perceptual_hash(1, 'ffffffffffffffff', 'd099e6d140d896b4')
        for label, info, change in (
            ('another file in the results', other, None),
            ('another type of number', fileinfo, lambda log: log.replace(b'"i8"', b'"f8"')),
            ('before phash_distance', fileinfo, lambda log: log.replace(b'"phash_distance"', b'"phash_match"')),
        ):
            with self.subTest(label), tempfile.TemporaryDirectory() as folder:
                results = [self._result(fileinfo, 80.0, numpy.int64(2), 560), self._result(other, 90.0, None, 560)]
                summary, whole, decoded = self._summaries_of(folder, results, info, change)
                self.assertEqual(summary, whole)
                self.assertTrue(decoded)

    def test_a_known_movie_takes_few_looks_at_the_disk(self):
        with tempfile.TemporaryDirectory() as folder:
            config = sample_config()
            config.failed_dir = Path(folder)
            config.min_file_size = 0
            config.write_namer_failed_log = config.add_columns_from_log = config.add_complete_column = True
            fileinfo = FileInfo()
            fileinfo.hashes = return_perceptual_hash(558, '0123456789abcdef', 'd099e6d140d896b4')

            def add(numbers):
                for number in numbers:
                    movie = config.failed_dir / f'Site - 2022-01-01 - Title {number}.mp4'
                    movie.write_bytes(b'movie')
                    write_log_file(movie, ComparisonResults([], fileinfo), config)

            def looks():
                actions.get_failed_files(config)
                with mock.patch('os.stat', wraps=os.stat) as stat, mock.patch('namer.command.parse_file_name', wraps=parse_file_name) as parse:
                    self.assertTrue(all(file['duration'] == 558 and file['log_time'] for file in actions.get_failed_files(config)))
                parse.assert_not_called()
                return stat.call_count

            add(range(10))
            before = looks()
            add(range(10, 20))
            self.assertLessEqual((looks() - before) / 10, 7)  # it and its log, 13 before

    def test_decoded_logs_are_not_kept(self):
        self.assertLessEqual(actions._read_failed_log_file.cache_info().maxsize, 16)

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

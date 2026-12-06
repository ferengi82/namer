"""
Test namer_watchdog.py
"""

import contextlib
import os
import tempfile
import threading
import time
from unittest import mock
from typing import Any
import unittest
from pathlib import Path

from loguru import logger
from mutagen.mp4 import MP4

from namer.ffmpeg import FFMpeg
from namer.configuration import NamerConfig
import schedule

from namer.watchdog import (
    RetrySchedule,
    _schedule_retry,
    create_watcher,
    done_copying,
    parse_retry_time,
    retry_failed,
    MovieWatcher,
)
from test import utils
from test.utils import Wait, new_ea, new_dorcel, validate_mp4_tags, validate_permissions, environment, sample_config, ProcessingTarget


def wait_until_processed(watcher: MovieWatcher, duration: int = 60):
    """
    Waits until all files have been moved out of watch/working dirs.
    """
    config = watcher.get_config()
    Wait().seconds(duration).checking(1).until(lambda: len(list(config.watch_dir.iterdir())) > 0 or len(list(config.work_dir.iterdir())) > 0).is_false()
    watcher.stop()


@contextlib.contextmanager
def make_watchdog_context(config: NamerConfig, targets=None):
    if targets is None:
        targets = []

    with environment(config) as (temp_dir, mock_tpdb, config):
        for target in targets:
            if target.file is None:
                target.setup(config.watch_dir)
        with create_watcher(config) as watcher:
            yield temp_dir, watcher, mock_tpdb


def remove_performer_genders(data: Any):
    single_scene = data['data']
    for json_performer in single_scene['performers']:
        if not json_performer['extra']:
            continue
        json_performer['extra']['gender'] = None


def remove_performers(data: Any):
    single_scene = data['data']
    single_scene['performers'] = []


class UnitTestAsTheDefaultExecution(unittest.TestCase):
    """
    Always test first.
    """

    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def test_done_copying_non_existent_file(self):
        """
        Test negatives.
        """
        non_path = Path('should_not_exist')
        self.assertFalse(done_copying(non_path))
        self.assertFalse(done_copying(None))

    def test_done_copying_waits_while_a_file_grows(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / 'movie.mp4'
            file.write_bytes(b'x')
            # left alone long ago: no waiting
            os.utime(file, (time.time() - 3600, time.time() - 3600))
            start = time.monotonic()
            self.assertTrue(done_copying(file))
            self.assertLess(time.monotonic() - start, 1)

            # still being written for 3 s: waits until it stayed quiet
            file.write_bytes(b'x')

            def grow():
                for _ in range(3):
                    time.sleep(1)
                    with open(file, 'ab') as out:
                        out.write(b'x')

            writer = threading.Thread(target=grow)
            with mock.patch('namer.watchdog.QUIET_SECONDS', 2), mock.patch('namer.watchdog.COPY_CHECK_SECONDS', 0.5):
                writer.start()
                self.assertTrue(done_copying(file))
            writer.join()
            self.assertEqual(file.stat().st_size, 4)

    def test_handler_collisions_success(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.write_namer_log = True
        config.min_file_size = 0
        targets: list[ProcessingTarget] = [new_ea(), new_ea(use_dir=False)]
        with make_watchdog_context(config, targets) as (temp_dir, watcher, fake_tpdb):
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240].mp4'
            output = MP4(output_file)
            self.assertEqual(output.get('\xa9nam'), ['Carmela Clutch: Fabulous Anal 3-Way!'])

            output_file2 = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240](1).mp4'
            output2 = MP4(output_file2)
            self.assertEqual(output2.get('\xa9nam'), ['Carmela Clutch: Fabulous Anal 3-Way!'])
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_handler_collisions_success_choose_best(self):
        """
        Test the handle function works for a directory.
        """
        okay = 'Big_Buck_Bunny_360_10s_2MB_h264.mp4'
        better = 'Big_Buck_Bunny_720_10s_2MB_h264.mp4'
        best = 'Big_Buck_Bunny_720_10s_2MB_h265.mp4'
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.write_namer_log = True
        config.min_file_size = 0
        config.preserve_duplicates = False
        config.max_desired_resolutions = -1
        config.desired_codec = ['hevc', 'h264']
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets: list[ProcessingTarget] = [new_ea(config.watch_dir, mp4_file_name=okay), new_ea(config.watch_dir, use_dir=False, post_stem='2', mp4_file_name=better), new_ea(config.watch_dir, use_dir=False, post_stem='1', mp4_file_name=best)]
            wait_until_processed(watcher, 120)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-720p].mp4'
            self.assertEqual(MP4(output_file).get('\xa9nam'), ['Carmela Clutch: Fabulous Anal 3-Way!'])
            results = FFMpeg().ffprobe(output_file)
            self.assertIsNotNone(results)
            if results:
                stream = results.get_default_video_stream()
                self.assertIsNotNone(stream)
                if stream:
                    self.assertEqual(stream.height, 720)
                    self.assertEqual(stream.codec_name, 'hevc')
            output_file2 = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-720p](1).mp4'
            self.assertFalse(output_file2.exists())

    def test_worse_copy_of_a_file_in_place_is_deleted_quietly(self):
        """
        preserve_duplicates off: a new copy worse than the file already in place goes, the file in place stays as it is
        (the deleted copy used to be tagged after all, which raised FileNotFoundError).
        """
        better = 'Big_Buck_Bunny_720_10s_2MB_h264.mp4'
        best = 'Big_Buck_Bunny_720_10s_2MB_h265.mp4'
        config = sample_config()
        config.min_file_size = 0
        config.preserve_duplicates = False
        config.max_desired_resolutions = -1
        config.desired_codec = ['hevc', 'h264']
        errors: list[str] = []
        sink = logger.add(lambda message: errors.append(str(message)), level='ERROR')
        try:
            with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
                in_place = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-720p].mp4'
                in_place.parent.mkdir(parents=True)
                in_place.write_bytes((Path(__file__).parent / best).read_bytes())
                before = in_place.read_bytes()
                target = new_ea(config.watch_dir, use_dir=False, mp4_file_name=better)
                wait_until_processed(watcher)
                self.assertFalse(target.get_file().exists())
                self.assertEqual(in_place.read_bytes(), before)
                self.assertFalse(in_place.with_name(in_place.stem + '(1).mp4').exists())
                self.assertEqual(list(config.failed_dir.iterdir()), [])
        finally:
            logger.remove(sink)
        # the fake ThePornDB answers 404 to phash searches
        self.assertEqual([error for error in errors if 'Server API error' not in error], [])

    def test_event_listener_success(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.min_file_size = 0
        config.write_namer_log = True
        config.min_file_size = 0
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [new_ea(config.watch_dir)]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240].mp4'
            output = MP4(output_file)
            self.assertEqual(output.get('\xa9nam'), ['Carmela Clutch: Fabulous Anal 3-Way!'])
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_event_listener_success_conversion(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.min_file_size = 0
        config.write_namer_log = True
        config.min_file_size = 0
        config.convert_container_to = 'mkv'
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [new_ea(config.watch_dir)]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240].mkv'
            self.assertTrue(output_file.exists())

    def test_handler_deeply_nested_success_no_dirname(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = False
        config.write_namer_log = True
        config.min_file_size = 0
        config.preserve_duplicates = True
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [
                new_ea(config.watch_dir / 'deeper' / 'and_deeper', use_dir=False),
                new_ea(config.watch_dir, post_stem='number2', use_dir=False),
            ]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240].mp4'
            validate_mp4_tags(self, output_file)
            self.assertTrue((output_file.parent / (output_file.stem + '_namer.json.gz')).exists())
            output_file2 = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240](1).mp4'
            validate_mp4_tags(self, output_file2)
            validate_permissions(self, output_file2, 664)
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_handler_deeply_nested_success_no_dirname_extra_files(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = False
        config.write_namer_log = True
        config.min_file_size = 0
        config.del_other_files = False
        config.new_relative_path_name = '{site}/{site} - {date} - {name}/{site} - {date} - {name}.{ext}'
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [
                new_ea(config.watch_dir / 'deeper' / 'and_deeper', use_dir=False),
            ]
            testfile = config.watch_dir / 'deeper' / 'testfile.txt'
            contents = 'Create a new text file!'
            with open(testfile, 'w', encoding='utf-8') as file:
                file.write(contents)
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'EvilAngel' / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way!' / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way!.mp4'
            validate_mp4_tags(self, output_file)
            validate_permissions(self, output_file, 664)
            output_test_file = config.dest_dir / 'EvilAngel' / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way!' / 'testfile.txt'
            self.assertEqual(output_test_file.read_text(), contents)
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_handler_deeply_nested_success(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.write_namer_log = True
        config.del_other_files = False
        config.min_file_size = 0
        config.set_dir_permissions = None
        config.set_file_permissions = None
        config.new_relative_path_name = './{network}/' + config.new_relative_path_name
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [
                new_ea(config.watch_dir / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way', use_dir=True),
            ]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            watcher.stop()
            output_file = config.dest_dir / 'GammaEnterprises' / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240].mp4'
            validate_mp4_tags(self, output_file)
            validate_permissions(self, output_file, 600)
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_handler_deeply_nested_success_missing_network(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.write_namer_log = True
        config.del_other_files = False
        config.min_file_size = 0
        config.set_dir_permissions = None
        config.set_file_permissions = None
        config.new_relative_path_name = './{network}/' + config.new_relative_path_name
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [
                new_dorcel(config.watch_dir, use_dir=True),
            ]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            watcher.stop()
            output_file = config.dest_dir / 'Dorcel Club' / 'Dorcel Club - 2021-12-23 - Peeping Tom [WEBDL-240].mp4'
            validate_permissions(self, output_file, 600)
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_handler_deeply_nested_success_custom_location(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.write_namer_log = True
        config.del_other_files = False
        config.min_file_size = 0
        config.set_dir_permissions = None
        config.set_file_permissions = None
        config.new_relative_path_name = '{site} - {date} - {name}/{site} - {date} - {name} - {uuid} - {external_id} - ({resolution}).{ext}'
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [
                new_ea(config.watch_dir / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way', use_dir=True),
            ]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way!' / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! - scenes1678283 - 198543 - (240).mp4'
            validate_mp4_tags(self, output_file)
            validate_permissions(self, output_file, 600)
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_handler_deeply_nested_success_bracked(self):
        """
        Test the handle function works for a directory.

        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.write_namer_log = True
        config.del_other_files = False
        config.min_file_size = 0
        config.set_dir_permissions = None
        config.set_file_permissions = None
        config.new_relative_path_name = '{site} - {date} - {name}/{site} - {date} - {name} - {uuid} - {external_id} - ({resolution}).{ext}'
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [
                new_ea(config.watch_dir / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! XXX [XvX]', post_stem='XXX [XvX]'),
            ]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way!' / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! - scenes1678283 - 198543 - (240).mp4'
            validate_mp4_tags(self, output_file)
            validate_permissions(self, output_file, 600)
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_handler_ignore(self):
        """
        Test the handle function works for a directory.
        """
        with make_watchdog_context(sample_config()) as (temp_dir, watcher, fake_tpdb):
            targets = [
                new_ea(watcher.get_config().watch_dir / '_UNPACK_stuff' / 'EvilAngel - Carmela Clutch Fabulous Anal 3-Way', use_dir=True),
            ]
            time.sleep(2)
            watcher.stop()
            self.assertTrue(targets[0].get_file().exists())

    def test_handler_failure(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.write_namer_log = True
        config.del_other_files = False
        config.min_file_size = 0
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [new_ea(config.watch_dir, use_dir=False, match=False)]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            relative = targets[0].get_file().relative_to(config.watch_dir)
            work_file = config.work_dir / relative
            self.assertFalse(work_file.exists())
            failed_file = config.failed_dir / relative
            self.assertTrue(failed_file.exists() and failed_file.is_file())
            failed_log_file = failed_file.parent / (failed_file.stem + '_namer.json.gz')
            self.assertTrue(failed_log_file.exists() and failed_log_file.is_file())
            retry_failed(config)
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertGreater(len(list(config.watch_dir.iterdir())), 0)

    def test_name_parser_success(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.write_namer_log = True
        config.min_file_size = 0
        config.name_parser = '{_site} - {_ts}{_name}.{_ext}'
        config.sites_with_no_date_info = ['evilangel']
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            targets = [
                new_ea(config.watch_dir / 'EvilAngel - Carmela Clutch Fabulous Anal 3-Way', use_dir=True),
            ]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            output_file = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240].mp4'
            validate_mp4_tags(self, output_file)
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)

    def test_missing_performers_gender_success(self):
        """
        Test files aren't lost when fields are missing.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.min_file_size = 0
        config.write_namer_log = True
        config.min_file_size = 0
        config.new_relative_path_name = '{performers}/{site} - {date} - {name}.{ext}'
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            remove_performer_genders(fake_tpdb._scenes['ea.full.json'])
            targets = [new_ea(config.watch_dir)]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'Carmela Clutch, Francesca Le' / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way!.mp4'
            self.assertTrue(output_file.is_file())
            output = MP4(output_file)
            self.assertEqual(output.get('\xa9nam'), ['Carmela Clutch: Fabulous Anal 3-Way!'])
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_missing_performers_success(self):
        """
        Test files aren't lost when fields are missing.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.min_file_size = 0
        config.write_namer_log = True
        config.min_file_size = 0
        config.new_relative_path_name = '{performers}/{site} - {date} - {name}.{ext}'
        with make_watchdog_context(config) as (temp_dir, watcher, fake_tpdb):
            remove_performers(fake_tpdb._scenes['ea.full.json'])
            targets = [new_ea(config.watch_dir)]
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way!.mp4'
            self.assertTrue(output_file.is_file())
            output = MP4(output_file)
            self.assertEqual(output.get('\xa9nam'), ['Carmela Clutch: Fabulous Anal 3-Way!'])
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)

    def test_name_parser_failure_with_startup_processing(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.write_namer_log = True
        config.min_file_size = 0
        config.name_parser = '{_site}{_sep}{_date}{_sep}{_ts}{_name}.{_ext}'
        targets = [
            new_ea(relative='EvilAngel - Carmela Clutch Fabulous Anal 3-Way/', use_dir=True),
        ]
        with make_watchdog_context(config, targets) as (temp_dir, watcher, fake_tpdb):
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            output_file = config.failed_dir / 'EvilAngel - Carmela Clutch Fabulous Anal 3-Way'
            self.assertTrue(output_file.exists() and output_file.is_dir())
            validate_permissions(self, output_file, 775)
            self.assertEqual(len(list(config.failed_dir.iterdir())), 1)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            self.assertEqual(len(list(config.dest_dir.iterdir())), 0)

    def test_fetch_trailer_write_nfo_success(self):
        """
        Test the handle function works for a directory.
        """
        config = sample_config()
        config.prefer_dir_name_if_available = True
        config.min_file_size = 0
        config.write_namer_log = True
        # TODO:
        # config.trailer_location = "Trailers/trailer.{ext}"
        config.min_file_size = 0
        config.write_nfo = True
        targets = [new_ea()]
        with make_watchdog_context(config, targets) as (temp_dir, watcher, fake_tpdb):
            wait_until_processed(watcher)
            self.assertFalse(targets[0].get_file().exists())
            self.assertEqual(len(list(config.work_dir.iterdir())), 0)
            output_file = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240].mp4'
            nfo_file = config.dest_dir / 'Evil Angel' / 'Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way! [WEBDL-240].nfo'
            output = MP4(output_file)
            self.assertEqual(output.get('\xa9nam'), ['Carmela Clutch: Fabulous Anal 3-Way!'])
            self.assertEqual(len(list(config.failed_dir.iterdir())), 0)
            self.assertEqual(len(list(config.watch_dir.iterdir())), 0)
            self.assertTrue(nfo_file.exists() and nfo_file.is_file() and nfo_file.stat().st_size != 0)


class RetryTimeParserTest(unittest.TestCase):
    def test_blank_or_none_is_disabled(self):
        self.assertEqual(parse_retry_time(None).mode, 'disabled')
        self.assertEqual(parse_retry_time('').mode, 'disabled')
        self.assertEqual(parse_retry_time('   ').mode, 'disabled')

    def test_disabled_keyword(self):
        self.assertEqual(parse_retry_time('disabled'), RetrySchedule('disabled', None, None))
        self.assertEqual(parse_retry_time('DISABLED'), RetrySchedule('disabled', None, None))
        self.assertEqual(parse_retry_time('  Disabled  '), RetrySchedule('disabled', None, None))

    def test_bare_hhmm_is_daily(self):
        self.assertEqual(parse_retry_time('03:42'), RetrySchedule('daily', '03:42', None))
        self.assertEqual(parse_retry_time('00:00'), RetrySchedule('daily', '00:00', None))
        self.assertEqual(parse_retry_time('23:59'), RetrySchedule('daily', '23:59', None))
        self.assertEqual(parse_retry_time('9:05'), RetrySchedule('daily', '9:05', None))

    def test_explicit_daily(self):
        self.assertEqual(parse_retry_time('daily 03:42'), RetrySchedule('daily', '03:42', None))
        self.assertEqual(parse_retry_time('  Daily   03:42  '), RetrySchedule('daily', '03:42', None))

    def test_weekly_default_day_is_monday(self):
        self.assertEqual(parse_retry_time('weekly 04:15'), RetrySchedule('weekly', '04:15', 'monday'))
        self.assertEqual(parse_retry_time('WEEKLY 04:15'), RetrySchedule('weekly', '04:15', 'monday'))

    def test_weekly_with_named_day(self):
        cases = [
            ('mon', 'monday'),
            ('Monday', 'monday'),
            ('tue', 'tuesday'),
            ('WED', 'wednesday'),
            ('weds', 'wednesday'),
            ('thu', 'thursday'),
            ('thurs', 'thursday'),
            ('FRI', 'friday'),
            ('sat', 'saturday'),
            ('sun', 'sunday'),
            ('sunday', 'sunday'),
        ]
        for token, canonical in cases:
            self.assertEqual(
                parse_retry_time(f'weekly {token} 04:15'),
                RetrySchedule('weekly', '04:15', canonical),
                msg=f'failed for weekly {token} 04:15',
            )

    def test_invalid_raises(self):
        bad_values = [
            'nonsense', '25:00', '03:60', 'weekly funday 03:00',
            'weekly 03:00 monday', 'daily', 'weekly', '3:42pm',
            'every monday at 3', 'monthly 03:00', 'disabled 03:00',
            '03:42 daily', '03', ':42', 'daily weekly 03:00',
        ]
        for bad in bad_values:
            with self.assertRaises(ValueError, msg=f'should reject {bad!r}'):
                parse_retry_time(bad)


class RetryTimeWiringTest(unittest.TestCase):
    def setUp(self):
        schedule.clear()

    def tearDown(self):
        schedule.clear()

    def test_daily_creates_daily_job(self):
        _schedule_retry(parse_retry_time('03:42'), sample_config())
        self.assertEqual(len(schedule.jobs), 1)
        job = schedule.jobs[0]
        self.assertEqual(job.unit, 'days')
        self.assertEqual(job.interval, 1)
        self.assertIsNone(job.start_day)
        self.assertEqual(job.at_time.hour, 3)
        self.assertEqual(job.at_time.minute, 42)

    def test_disabled_creates_no_job(self):
        _schedule_retry(parse_retry_time('disabled'), sample_config())
        self.assertEqual(schedule.jobs, [])

    def test_weekly_default_monday(self):
        _schedule_retry(parse_retry_time('weekly 04:15'), sample_config())
        self.assertEqual(len(schedule.jobs), 1)
        job = schedule.jobs[0]
        self.assertEqual(job.unit, 'weeks')
        self.assertEqual(job.interval, 1)
        self.assertEqual(job.start_day, 'monday')
        self.assertEqual(job.at_time.hour, 4)
        self.assertEqual(job.at_time.minute, 15)

    def test_weekly_named_day(self):
        _schedule_retry(parse_retry_time('weekly wednesday 23:00'), sample_config())
        self.assertEqual(len(schedule.jobs), 1)
        job = schedule.jobs[0]
        self.assertEqual(job.unit, 'weeks')
        self.assertEqual(job.start_day, 'wednesday')
        self.assertEqual(job.at_time.hour, 23)
        self.assertEqual(job.at_time.minute, 0)


if __name__ == '__main__':
    unittest.main()

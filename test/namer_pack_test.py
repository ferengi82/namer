"""
Folders with several movies: namer handles a folder as one scene, so all movies but one would be lost.
"""

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from loguru import logger

from namer import namer as namer_module
from namer.command import make_command
from namer.namer import process_file
from namer.watchdog import create_watcher, retry_failed
from test import utils
from test.utils import Wait, environment, new_ea, sample_config


def pack_config():
    config = sample_config()
    config.prefer_dir_name_if_available = True
    config.del_other_files = True
    return config


def add_second_movie(folder: Path) -> Path:
    second = folder / 'sub' / 'second.mp4'
    second.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(next(folder.glob('*.mp4')), second)
    return second


class PackTest(unittest.TestCase):
    """
    No movie of a pack may be deleted or moved away from the others.
    """

    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def test_watchdog_leaves_pack_in_watch_dir(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.watch_dir, post_stem=' pack').get_file()
            second = add_second_movie(first.parent)
            single = new_ea(config.watch_dir, use_dir=False).get_file()
            with create_watcher(config) as watcher:
                Wait().seconds(60).checking(1).until(lambda: len(list(config.dest_dir.rglob('*.mp4'))) > 0 and not list(config.work_dir.iterdir())).is_true()
                watcher.stop()
            self.assertFalse(single.exists())
            self.assertTrue(first.is_file())
            self.assertTrue(second.is_file())
            self.assertEqual(len(list(config.dest_dir.rglob('*.mp4'))), 1)

    def test_retry_leaves_pack_in_failed_dir(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.failed_dir, post_stem=' pack').get_file()
            second = add_second_movie(first.parent)
            single = new_ea(config.failed_dir, use_dir=False).get_file()
            retry_failed(config)
            self.assertTrue(first.is_file())
            self.assertTrue(second.is_file())
            self.assertEqual([file.name for file in config.watch_dir.iterdir()], [single.name])

    def test_processing_moves_whole_pack_to_failed_dir(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.work_dir).get_file()
            second = add_second_movie(first.parent)
            command = make_command(first.parent, config, is_auto=False)
            self.assertIsNone(process_file(command))
            for file in (first, second):
                self.assertTrue((config.failed_dir / file.relative_to(config.work_dir)).is_file())
            self.assertEqual(list(config.dest_dir.rglob('*.mp4')), [])
            self.assertEqual(list(config.work_dir.iterdir()), [])

    def test_movie_arriving_while_processing_is_kept(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.work_dir).get_file()
            command = make_command(first.parent, config)
            real_match = namer_module.match
            second = []

            def match_while_copying(*args, **kwargs):
                second.append(add_second_movie(first.parent))
                return real_match(*args, **kwargs)

            with patch.object(namer_module, 'match', match_while_copying):
                self.assertIsNone(process_file(command))
            for file in (first, second[0]):
                self.assertTrue((config.failed_dir / file.relative_to(config.work_dir)).is_file())
            self.assertEqual(list(config.dest_dir.rglob('*.mp4')), [])

    def test_small_sample_does_not_make_a_pack(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.work_dir, mp4_file_name='Big_Buck_Bunny_720_10s_2MB_h264.mp4').get_file()
            config.min_file_size = 1
            (first.parent / 'sample.mp4').write_bytes(b'0' * 1000)
            process_file(make_command(first.parent, config))
            self.assertEqual(len(list(config.dest_dir.rglob('*.mp4'))), 1)
            self.assertEqual(list(config.failed_dir.iterdir()), [])


if __name__ == '__main__':
    unittest.main()

"""
A folder still being copied in: its first movie is complete while the others are on their way. Moved away then, rsync could
not finish them, and what is a pack passed for a single movie.
"""

import os
import tempfile
import time
import unittest
from pathlib import Path
from queue import Queue
from unittest import mock

from namer.command import is_pack
from namer.watchdog import MovieEventHandler, MovieWatcher
from test.utils import Wait, sample_config


def _file(path: Path, size: int = 1000, age: float = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'x' * size)
    os.utime(path, (time.time() - age,) * 2)
    return path


class ArrivingFolderTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(temp.cleanup)
        self.config = sample_config()
        self.config.min_file_size = 0
        for name in ('watch_dir', 'work_dir', 'failed_dir', 'dest_dir'):
            directory = Path(temp.name).resolve() / name
            directory.mkdir()
            setattr(self.config, name, directory)
        self.folder = self.config.watch_dir / 'Site.22.01.03.Title'
        self.movie = _file(self.folder / 'movie.mp4', age=100)
        self.queued: list = []
        quiet = mock.patch('namer.watchdog.QUIET_SECONDS', 1)
        quiet.start()
        self.addCleanup(quiet.stop)
        self.handler = MovieEventHandler(self.config, self.queued.append, Queue())

    def test_folder_waits_for_its_last_file(self):
        other = _file(self.folder / '.other.nfo.a1B2c3')
        self.handler.prepare_file_for_processing(self.movie)
        for size in (2000, 3000):
            time.sleep(0.6)
            _file(other, size)
            self.handler.take_up_arrived()
            self.assertEqual(self.queued, [])
            self.assertTrue(self.movie.is_file())

        time.sleep(1.1)
        self.handler.take_up_arrived()
        self.assertEqual([command.input_file.name for command in self.queued], [self.folder.name])
        self.assertFalse(self.folder.exists())

    def test_time_of_change_in_the_future(self):
        _file(self.folder / 'movie.nfo', age=-10000)
        self.handler.prepare_file_for_processing(self.movie)
        self.assertEqual(self.queued, [])
        time.sleep(1.1)
        self.handler.take_up_arrived()
        self.assertEqual(len(self.queued), 1)

    def test_complete_folder_and_single_file_do_not_wait(self):
        _file(self.folder / 'movie.nfo', age=100)
        self.handler.prepare_file_for_processing(self.movie)
        self.handler.prepare_file_for_processing(_file(self.config.watch_dir / 'Site.22.01.04.Single.mp4'))
        self.assertEqual(len(self.queued), 2)

    def test_other_files_are_deleted_later(self):
        self.config.del_other_files = True
        self.config.extra_sleep_time = 50
        _file(self.folder / 'movie.nfo', age=20)
        self.handler.prepare_file_for_processing(self.movie)
        self.assertEqual(self.queued, [])

    def test_folder_taken_away_meanwhile(self):
        _file(self.folder / 'movie.nfo')
        self.handler.prepare_file_for_processing(self.movie)
        self.folder.rename(self.config.failed_dir / 'elsewhere')
        self.handler.take_up_arrived()
        self.assertEqual(self.queued, [])

    def test_watcher_comes_back_to_it(self):
        self.config.web = False
        _file(self.folder / 'movie.nfo')
        with mock.patch('namer.watchdog.handle', self.queued.append):
            with MovieWatcher(self.config) as watcher:
                Wait().seconds(15).checking(0.2).until(lambda: bool(self.queued)).is_true()
                watcher.stop()

    def test_movie_rsync_could_not_finish_makes_a_pack(self):
        self.assertFalse(is_pack(self.folder, self.config))
        left = _file(self.folder / '.movie.mp4.a1B2c3', age=100)
        # what an interrupted copy of the same movie left
        self.assertFalse(is_pack(self.folder, self.config))
        left.rename(self.folder / '.other movie.MP4.a1B2c3')
        self.assertTrue(is_pack(self.folder, self.config))
        (self.folder / '.other movie.MP4.a1B2c3').rename(self.folder / '.other.nfo.a1B2c3')
        self.assertFalse(is_pack(self.folder, self.config))


if __name__ == '__main__':
    unittest.main()

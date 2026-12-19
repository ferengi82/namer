"""
Files that come and go, and folders, as the web interface and the configuration check meet them.
"""

import tempfile
import time
import unittest
from pathlib import Path
from queue import Queue
from threading import Lock
from unittest import mock

from loguru import logger

from namer import configuration_utils
from namer.command import make_command
from namer.web import actions
from namer.web.actions import SearchType
from test import utils
from test.utils import sample_config

WATCHDOG_DIRS = ['watch_dir', 'work_dir', 'failed_dir', 'dest_dir']


class WebActionsTest(unittest.TestCase):
    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.config = sample_config()
        self.config.min_file_size = 0
        self.config.allow_delete_files = True
        for name in WATCHDOG_DIRS:
            # each name starts with the one of the watch dir
            self.use_dir(name, 'media' if name == 'watch_dir' else f'media_{name}')

    def use_dir(self, name: str, path: str):
        (self.root / path).mkdir(parents=True, exist_ok=True)
        setattr(self.config, name, self.root / path)

    def failed_movie(self, name: str) -> Path:
        movie = self.config.failed_dir / name
        movie.parent.mkdir(parents=True, exist_ok=True)
        movie.write_bytes(b'x')
        return movie

    def verify(self, name: str) -> bool:
        return getattr(configuration_utils, '__verify_dir')(self.config, name, [other for other in WATCHDOG_DIRS if other != name])

    def test_dirs_may_start_with_the_same_letters(self):
        for name in WATCHDOG_DIRS:
            with self.subTest(name):
                self.assertTrue(self.verify(name))

    def test_dirs_must_not_be_nested_or_the_same(self):
        for path in ('media/inside', 'media'):
            with self.subTest(path):
                self.use_dir('dest_dir', path)
                self.assertFalse(self.verify('dest_dir'))

    def test_dangling_link_in_work_dir(self):
        self.use_dir('work_dir', 'work')
        try:
            (self.config.work_dir / 'link').symlink_to(self.root / 'nowhere')
        except OSError:
            self.skipTest('no right to create links')
        self.assertTrue(self.verify('work_dir'))

    def test_failed_file_vanishes_while_listing(self):
        gone, _ = self.failed_movie('gone.mp4'), self.failed_movie('stays.mp4')
        gather = actions.gather_target_files_from_dir

        def vanishing(*args):
            commands = list(gather(*args))
            gone.unlink()
            return commands

        with mock.patch.object(actions, 'gather_target_files_from_dir', vanishing):
            self.assertEqual([file['file'] for file in actions.get_failed_files(self.config)], ['stays.mp4'])

    def test_new_files_are_probed_at_the_same_time(self):
        """
        One after the other took minutes for thousands of movies, and the first look at the page waited for it.
        """
        self.config.write_namer_failed_log = True
        self.config.add_columns_from_log = True
        names = [f'movie{number:02d}.mp4' for number in range(24)]
        for name in names:
            self.failed_movie(name)
        lock, running, most, probed = Lock(), 0, 0, []

        def slow_probe(file):
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
                probed.append(file.name)
            time.sleep(0.05)
            with lock:
                running -= 1
            return None

        with mock.patch.object(self.config.ffmpeg, 'ffprobe', side_effect=slow_probe):
            order = [command.target_movie_file.name for command in actions.gather_target_files_from_dir(self.config.failed_dir, self.config)]
            for _ in range(2):
                self.assertEqual([file['file'] for file in actions.get_failed_files(self.config)], order)
        self.assertGreater(most, 1)
        self.assertLessEqual(most, 8)
        self.assertEqual(sorted(probed), names)  # each once, the second look needs none

    def test_queue_does_not_wait_for_the_failed_dir(self):
        """
        Queued files are in the work dir, neither their log nor their duration is asked for.
        """
        self.config.write_namer_failed_log = True
        self.config.add_columns_from_log = True
        movie = self.config.work_dir / 'movie.mp4'
        movie.write_bytes(b'x')
        queue: Queue = Queue()
        queue.put(make_command(movie, self.config))
        with mock.patch.object(actions, '_reading_new_files') as reading:
            self.assertEqual([file['name'] for file in actions.get_queued_files(queue, self.config)], ['movie'])
        reading.__enter__.assert_not_called()

    def test_only_files_in_the_failed_dir_get_a_path(self):
        """
        The path is what the buttons of the page work with.
        """
        inside, outside = self.failed_movie('folder/inside.mp4'), self.config.watch_dir / 'outside.mp4'
        outside.write_bytes(b'x')
        queue: Queue = Queue()
        for movie in (inside, outside):
            queue.put(make_command(movie, self.config))
        self.assertEqual([file['file'] for file in actions.get_queued_files(queue, self.config)], [str(Path('folder') / 'inside.mp4'), None])

    def test_queued_file_vanishes(self):
        gone, stays = self.failed_movie('gone.mp4'), self.failed_movie('stays.mp4')
        queue: Queue = Queue()
        for item in (make_command(gone, self.config), make_command(stays, self.config), None):
            queue.put(item)
        gone.unlink()
        self.assertEqual([file['name'] for file in actions.get_queued_files(queue, self.config)], ['stays'])

    def test_delete_takes_the_log_beside_the_movie(self):
        movie = self.failed_movie('folder/movie.mp4')
        log = movie.with_name('movie_namer.json.gz')
        log.write_bytes(b'')
        other = self.config.failed_dir / 'movie_namer.json.gz'  # of another movie with the same name
        other.write_bytes(b'')
        self.assertTrue(actions.delete_file('folder/movie.mp4', self.config))
        self.assertFalse(log.exists())
        self.assertTrue(other.exists())

    def test_delete_keeps_other_files_of_a_folder(self):
        movie = self.failed_movie('folder/movie.mp4')
        subtitle = movie.with_name('movie.srt')
        subtitle.write_bytes(b'')
        self.assertTrue(actions.delete_file('folder/movie.mp4', self.config))
        self.assertTrue(subtitle.exists())

    def test_no_phash_no_search(self):
        """
        Without a phash the request has no condition: ThePornDB would answer with any scenes.
        """
        self.failed_movie('broken.mp4')
        with mock.patch.object(actions, 'calculate_phash', return_value=None), mock.patch.object(actions, '__request_response_json_object', return_value='') as request:
            result = actions.get_phash_results('broken.mp4', SearchType.ANY, self.config)
        request.assert_not_called()
        self.assertEqual(result, {'file': 'broken.mp4', 'files': []})


if __name__ == '__main__':
    unittest.main()

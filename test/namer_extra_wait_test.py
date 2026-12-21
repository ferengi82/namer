"""
extra_sleep_time: the wait for other files of a directory runs for all movies that arrived together, not one after the other.
"""

import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from queue import Queue
from unittest import mock

from loguru import logger
from watchdog.events import FileCreatedEvent

from namer.watchdog import STOPPING, MovieEventHandler, MovieWatcher, without_long_prefix
from test.utils import sample_config

MOVIE = Path(__file__).resolve().parent / 'Site.22.01.01.painful.pun.XXX.720p.xpost.mp4'


class ExtraWaitTest(unittest.TestCase):
    def setUp(self):
        # pylint: disable=consider-using-with
        tmpdir = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(tmpdir.cleanup)
        self.addCleanup(STOPPING.clear)
        self.dir = Path(tmpdir.name).resolve()
        self.config = sample_config()
        self.config.min_file_size = 0
        self.config.web = False
        self.config.del_other_files = True
        for name in ('watch', 'work', 'failed', 'dest', 'incoming'):
            (self.dir / name).mkdir()
            if name != 'incoming':
                setattr(self.config, f'{name}_dir', self.dir / name)

    def _release(self, parent: str, name: str) -> Path:
        release = self.dir / parent / name
        release.mkdir()
        shutil.copy(MOVIE, release / f'{name}.mp4')
        os.utime(release / f'{name}.mp4', (time.time() - 3600,) * 2)  # downloaded a while ago, moved in just now
        return release

    def test_movies_arriving_together_wait_together(self):
        self.config.extra_sleep_time = 3
        names = [f'Site.22.01.0{number}.Title' for number in range(1, 6)]
        for name in names:
            self._release('incoming', name)
        taken = {}
        watcher = MovieWatcher(self.config)
        with mock.patch('namer.watchdog.handle', lambda command: taken.setdefault(command.target_directory.name, (time.monotonic(), sorted(file.name for file in command.target_directory.iterdir())))):
            watcher.start()
            try:
                time.sleep(1.5)
                start = time.monotonic()
                for name in names:
                    (self.dir / 'incoming' / name).rename(self.dir / 'watch' / name)
                time.sleep(1.5)
                for name in names:  # a file that comes later still belongs to its movie
                    (self.dir / 'watch' / name / 'late.nfo').write_text('late')
                while len(taken) < len(names) and time.monotonic() - start < 30:
                    time.sleep(0.05)
            finally:
                watcher.stop()
        self.assertEqual(sorted(taken), names)
        waited = [moment - start for moment, _ in taken.values()]
        self.assertGreaterEqual(min(waited), 2.9)
        self.assertLess(max(waited), 9)  # five times 3 seconds one after the other
        for name, (_, files) in taken.items():
            self.assertEqual(files, sorted([f'{name}.mp4', 'late.nfo']))

    def test_wait_counts_from_the_last_change(self):
        self.config.extra_sleep_time = 2
        release = self._release('watch', 'Site.22.01.01.Title')
        queued = []
        event = FileCreatedEvent(str(release / f'{release.name}.mp4'))
        event.noticed = time.time() - 100  # waited behind others, but the movie was completed only now
        start = time.monotonic()
        MovieEventHandler(self.config, queued.append, Queue()).on_any_event(event)
        self.assertEqual(len(queued), 1)
        self.assertGreaterEqual(time.monotonic() - start, 1.5)

    def test_movie_gone_before_the_wait(self):
        release = self._release('watch', 'Site.22.01.01.Title')
        movie = release / f'{release.name}.mp4'
        queued, errors = [], []
        sink = logger.add(errors.append, level='ERROR')
        self.addCleanup(logger.remove, sink)
        with mock.patch('namer.watchdog.done_copying', side_effect=lambda file: file.unlink() is None):
            MovieEventHandler(self.config, queued.append, Queue()).on_any_event(FileCreatedEvent(str(movie)))
        self.assertEqual((queued, errors), ([], []))

    def test_windows_long_path_of_a_vanished_file(self):
        # Python 3.13 on Windows: resolve() of a file deleted a moment ago (namer's own .unfinished) returns the long form \\?\C:\...,
        # which did not count as in the watch dir and was logged as an error
        part = self.dir / 'watch' / 'movie.mp4.unfinished'
        errors = []
        sink = logger.add(errors.append, level='ERROR')
        self.addCleanup(logger.remove, sink)
        resolve = Path.resolve
        with mock.patch.object(Path, 'resolve', lambda path, *args, **kwargs: Path('\\\\?\\' + str(resolve(path, *args, **kwargs)))):
            MovieEventHandler(self.config, [].append, Queue()).on_any_event(FileCreatedEvent(str(part)))
        self.assertEqual(errors, [])
        for long, short in (('\\\\?\\C:\\watch\\a.mp4', 'C:\\watch\\a.mp4'), ('\\\\?\\UNC\\server\\share\\a.mp4', '\\\\server\\share\\a.mp4'), ('/watch/a.mp4', '/watch/a.mp4')):
            with self.subTest(long):
                self.assertEqual(str(without_long_prefix(Path(long))), str(Path(short)))

    def test_stopping_does_not_sit_out_the_wait(self):
        self.config.extra_sleep_time = 15
        release = self._release('watch', 'Site.22.01.01.Title')
        queued = []
        handler = MovieEventHandler(self.config, queued.append, Queue())
        thread = threading.Thread(target=handler.on_any_event, args=(FileCreatedEvent(str(release / f'{release.name}.mp4')),), daemon=True)
        thread.start()
        time.sleep(0.5)
        STOPPING.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(queued, [])
        self.assertTrue((release / f'{release.name}.mp4').is_file())  # left for the next start


if __name__ == '__main__':
    unittest.main()

"""
Movies must survive, and namer must go on watching, when disks, shares and directories misbehave.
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

from watchdog.events import FileCreatedEvent

import namer.watchdog
from namer.command import find_target_file, make_command, move_command_files, move_to_final_location
from namer.comparison_results import LookedUpFileInfo
from namer.database import search_file_in_database, write_file_to_database
from namer.models import db
from namer.videophash import return_perceptual_hash
from namer.watchdog import MovieEventHandler, MovieWatcher, done_copying
from namer.web.actions import is_acceptable_file
from test.utils import sample_config

MOVIE = Path(__file__).resolve().parent / 'Site.22.01.01.painful.pun.XXX.720p.xpost.mp4'


def _wait_for(condition, seconds: float = 20) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


class ResilienceTest(unittest.TestCase):
    def setUp(self):
        # pylint: disable=consider-using-with
        tmpdir = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(tmpdir.cleanup)
        self.dir = Path(tmpdir.name).resolve()
        self.config = sample_config()
        self.config.min_file_size = 0
        self.config.web = False
        for name in ('watch', 'work', 'failed', 'dest'):
            (self.dir / name).mkdir()
            setattr(self.config, f'{name}_dir', self.dir / name)

    def _metadata(self, command, name: str) -> LookedUpFileInfo:
        metadata = LookedUpFileInfo()
        metadata.site, metadata.date, metadata.name, metadata.performers = 'Site', '2022-01-03', name, []
        metadata.original_parsed_filename = command.parsed_file
        return metadata

    def test_movie_named_right_already_is_not_its_own_duplicate(self):
        self.config.preserve_duplicates = False
        self.config.inplace_name = '{site} - {date} - {name}.{ext}'
        movie = self.dir / 'dest' / 'Site - 2022-01-03 - Title.mp4'
        shutil.copy(MOVIE, movie)
        for _ in range(2):
            command = make_command(movie, self.config, inplace=True)
            self.assertIsNotNone(command)
            result = move_to_final_location(command, self._metadata(command, 'Title'))
            self.assertEqual(result.target_movie_file, movie)
            self.assertFalse(result.kept_existing)
            self.assertEqual(movie.read_bytes(), MOVIE.read_bytes())

    def test_scenes_sharing_a_directory_keep_their_other_files(self):
        self.config.del_other_files = False
        self.config.new_relative_path_name = '{site}/{name}.{ext}'
        for name in ('One', 'Two'):
            source = self.dir / 'work' / f'Site.22.01.03.{name}'
            source.mkdir()
            shutil.copy(MOVIE, source / f'{name}.mp4')
            (source / 'cover.jpg').write_text(name)
            command = make_command(source, self.config)
            move_to_final_location(command, self._metadata(command, name))
        covers = sorted(file.read_text() for file in (self.dir / 'dest' / 'Site').glob('cover*.jpg'))
        self.assertEqual(covers, ['One', 'Two'])

    def test_sample_is_not_the_movie(self):
        (self.dir / 'watch' / 'sample.mp4').write_bytes(b'0' * 1000)
        movie = self.dir / 'watch' / 'movie.mkv'
        movie.write_bytes(b'0' * 3_000_000)
        self.assertEqual(find_target_file(self.dir / 'watch', self.config), movie)
        # an unnamed one: too small to be a movie
        (self.dir / 'watch' / 'sample.mp4').rename(self.dir / 'watch' / 'trailer.mp4')
        self.config.min_file_size = 1
        self.assertEqual(find_target_file(self.dir / 'watch', self.config), movie)
        # with nothing else there, the small one is still found (web ui, ignore_file_restrictions)
        movie.unlink()
        self.assertEqual(find_target_file(self.dir / 'watch', self.config), self.dir / 'watch' / 'trailer.mp4')

    def test_failed_copy_leaves_no_half_movie(self):
        source = self.dir / 'watch' / 'Site.22.01.03.Title.mp4'
        shutil.copy(MOVIE, source)

        def disk_full(_, target, **__):
            Path(target).write_bytes(b'half')
            raise OSError(28, 'No space left on device')

        with mock.patch('namer.command.shutil.move', disk_full), self.assertRaises(OSError):
            move_command_files(make_command(source, self.config), self.dir / 'work')
        self.assertEqual(list((self.dir / 'work').iterdir()), [])
        self.assertEqual(source.read_bytes(), MOVIE.read_bytes())

    def test_time_of_change_in_the_future(self):
        movie = self.dir / 'watch' / 'movie.mkv'
        movie.write_bytes(b'0')
        os.utime(movie, (time.time() + 86400,) * 2)
        result = []
        with mock.patch('namer.watchdog.QUIET_SECONDS', 0.5), mock.patch('namer.watchdog.COPY_CHECK_SECONDS', 0.1):
            thread = threading.Thread(target=lambda: result.append(done_copying(movie)), daemon=True)
            thread.start()
            thread.join(10)
        self.assertEqual(result, [True])

    def test_error_in_an_event_does_not_reach_the_observer(self):
        (self.dir / 'watch' / 'movie.mkv').write_bytes(b'0')
        handler = MovieEventHandler(self.config, lambda command: None, Queue())
        with mock.patch('namer.watchdog.done_copying', side_effect=OSError(116, 'Stale file handle')) as failing:
            handler.on_any_event(FileCreatedEvent(str(self.dir / 'watch' / 'movie.mkv')))
        failing.assert_called_once()

    def test_watch_dir_gone_for_a_moment(self):
        watch, away = self.dir / 'watch', self.dir / 'away'
        processed = []
        watcher = MovieWatcher(self.config)
        with mock.patch.object(namer.watchdog, 'process_file', lambda command: processed.append(command.target_movie_file.name)):
            thread = threading.Thread(target=watcher.run, daemon=True)
            thread.start()
            try:
                (watch / 'first.mkv').write_bytes(b'0')
                self.assertTrue(_wait_for(lambda: 'first.mkv' in processed), processed)
                watch.rename(away)
                self.assertTrue(_wait_for(lambda: watcher._MovieWatcher__watch_dir_lost))
                (away / 'meanwhile.mkv').write_bytes(b'0')
                away.rename(watch)
                self.assertTrue(_wait_for(lambda: 'meanwhile.mkv' in processed), processed)
                (watch / 'afterwards.mkv').write_bytes(b'0')
                self.assertTrue(_wait_for(lambda: 'afterwards.mkv' in processed), processed)
            finally:
                watcher.stop()
                thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(processed), ['afterwards.mkv', 'first.mkv', 'meanwhile.mkv'])

    def test_phash_stored_twice_is_still_found(self):
        if db.provider is None:
            db.bind(provider='sqlite', filename=':memory:')
            db.generate_mapping(create_tables=True)
        movie = self.dir / 'failed' / 'movie.mkv'
        movie.write_bytes(b'0')
        self.assertIsNone(search_file_in_database(movie))
        for _ in range(2):
            write_file_to_database(movie, return_perceptual_hash(5, '88982eebd3552d9c', 'ae547a6b1d8488bc'))
        found = search_file_in_database(movie)
        self.assertEqual(found.phash if found else None, '88982eebd3552d9c')

    def test_web_ui_stays_in_the_failed_dir(self):
        (self.dir / 'failed_other').mkdir()
        for name in ('failed', 'failed_other'):
            (self.dir / name / 'movie.mkv').write_bytes(b'0')
        self.assertTrue(is_acceptable_file(self.config.failed_dir / 'movie.mkv', self.config))
        self.assertFalse(is_acceptable_file(self.config.failed_dir / '..' / 'failed_other' / 'movie.mkv', self.config))


if __name__ == '__main__':
    unittest.main()

"""
Moves between file systems are copies, which can fail half way: neither the movie nor the space may be lost.
"""

import errno
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from loguru import logger

from namer.command import copy_whole, gather_target_files_from_dir, make_command, move_command_files, move_file, write_log_file
from namer.comparison_results import ComparisonResults
from namer.ffmpeg import FFMpeg
from namer.unfinished import PART_SUFFIX, keep_journal, writing
from namer.watchdog import delete_abandoned_parts, return_work_dir_leftovers
from test import utils
from test.utils import sample_config


class MoveTest(unittest.TestCase):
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
        self.config.work_dir = self.root / 'work'
        self.config.work_dir.mkdir()
        self.scene = self.root / 'watch' / 'Site.22.01.01.Name'
        (self.scene / 'extras').mkdir(parents=True)
        self.files = [Path('cover.jpg'), Path('extras') / 'more.txt', Path('movie.mp4')]
        for file in self.files:
            (self.scene / file).write_bytes(str(file).encode())

    @staticmethod
    def content(directory: Path):
        return sorted(file.relative_to(directory) for file in directory.rglob('*') if file.is_file())

    @staticmethod
    def disk_full(source, target, **_):
        target = Path(target)
        (target / 'extras').mkdir(parents=True)
        shutil.copy(Path(source) / 'cover.jpg', target / 'cover.jpg')
        (target / 'movie.mp4').write_bytes(b'mov')
        raise shutil.Error([(str(source), str(target), os.strerror(errno.ENOSPC))])

    @staticmethod
    def source_is_read_only(source, target, **_):
        shutil.copytree(source, target)
        (Path(source) / 'cover.jpg').unlink()
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(source))

    def test_half_copied_directory_is_removed(self):
        command = make_command(self.scene, self.config)
        with mock.patch('namer.command.shutil.move', self.disk_full), self.assertRaises(OSError):
            move_command_files(command, self.config.work_dir)
        self.assertEqual(self.content(self.scene), self.files)
        self.assertEqual(list(self.config.work_dir.iterdir()), [])

    def test_complete_copy_stays_once_the_source_is_being_deleted(self):
        target = self.config.work_dir / self.scene.name
        with mock.patch('namer.command.shutil.move', self.source_is_read_only), self.assertRaises(OSError):
            move_file(self.scene, target)
        self.assertEqual(self.content(target), self.files)

    def test_directory_that_was_there_before_stays(self):
        target = self.config.work_dir / self.scene.name
        target.mkdir()
        (target / 'other.mp4').write_bytes(b'other')
        with mock.patch('namer.command.shutil.move', side_effect=OSError(errno.ENOSPC, 'full')), self.assertRaises(OSError):
            move_file(self.scene, target)
        self.assertEqual(self.content(target), [Path('other.mp4')])

    def test_directory_is_moved(self):
        target = self.config.work_dir / self.scene.name
        move_file(self.scene, target)
        self.assertFalse(self.scene.exists())
        self.assertEqual(self.content(target), self.files)

    def test_namer_killed_while_converting(self):
        """
        The half written mp4 was taken for the movie after the next start, and the original for a file beside it.
        """

        def killed(args):
            Path(args[-1]).write_bytes(b'half a movie')
            raise KeyboardInterrupt

        self.config.watch_dir = self.root / 'new'
        self.config.watch_dir.mkdir()
        for folder in (self.config.work_dir, self.config.work_dir / 'Site.22.01.02.Other'):
            with self.subTest(folder.name):
                folder.mkdir(exist_ok=True)
                movie = folder / 'Site.22.01.02.Other.mkv'
                movie.write_bytes(b'the whole movie')
                ffmpeg = FFMpeg()
                with mock.patch.object(ffmpeg, 'ffprobe', return_value=None), mock.patch.object(ffmpeg, '_run_ffmpeg', side_effect=killed), self.assertRaises(KeyboardInterrupt):
                    ffmpeg.convert(movie, movie.with_suffix('.mp4'))
                self.assertEqual(len(list(folder.iterdir())), 2)
                return_work_dir_leftovers(self.config)
                self.assertEqual(list(self.config.work_dir.iterdir()), [])
                found = list(gather_target_files_from_dir(self.config.watch_dir, self.config))
                self.assertEqual([command.target_movie_file.read_bytes() for command in found], [b'the whole movie'])
                self.assertEqual([file.suffix for file in self.content(self.config.watch_dir)], ['.mkv'])
                shutil.move(self.config.watch_dir / folder.name if folder != self.config.work_dir else self.config.watch_dir / movie.name, self.root / f'done {folder.name}')

    def test_namer_killed_while_changing_the_default_sound(self):
        movie = self.scene / 'movie.mp4'
        ffmpeg = FFMpeg()

        def killed(args):
            Path(args[-1]).write_bytes(b'half a movie, but larger than the whole')
            raise KeyboardInterrupt

        with mock.patch.object(ffmpeg, 'get_audio_stream_for_lang', return_value=1), mock.patch.object(ffmpeg, '_run_ffmpeg', side_effect=killed), self.assertRaises(KeyboardInterrupt):
            ffmpeg.update_audio_stream_if_needed(movie, 'eng')
        command = make_command(self.scene, self.config)
        self.assertEqual(command and command.target_movie_file, movie)

    def test_namer_killed_while_copying_to_another_file_system(self):
        """
        The half copied movie had its final name already. Without preserve_duplicates it could win against the whole
        one in the next run, which was then deleted.
        """

        def killed(_, target, **__):
            Path(target).write_bytes(b'half')
            raise KeyboardInterrupt

        for source in (self.scene / 'movie.mp4', self.scene):
            with self.subTest(source.name):
                target = self.config.work_dir / source.name
                other_file_system = mock.patch('os.rename', side_effect=OSError(errno.EXDEV, os.strerror(errno.EXDEV)))
                # killed: nothing is cleaned up any more
                with other_file_system, mock.patch('shutil.copy2', killed), mock.patch('namer.command.Path.unlink'), self.assertRaises(KeyboardInterrupt):
                    move_file(source, target)
                self.assertEqual(self.content(self.scene), self.files)
                left = self.content(self.config.work_dir)
                self.assertEqual([file.suffix for file in left], [PART_SUFFIX])

                # the next run takes the same name for it: nothing is left over
                with other_file_system:
                    if target.is_dir():
                        shutil.copytree(source, target, dirs_exist_ok=True, copy_function=copy_whole)
                        self.assertEqual(self.content(target), self.files)
                    else:
                        move_file(source, target)
                        self.assertEqual(self.content(self.config.work_dir), [Path('movie.mp4')])
                        self.assertEqual(target.read_bytes(), b'movie.mp4')
                        self.assertFalse(source.exists())
                        move_file(target, source)

    def test_unfinished_files_are_deleted_unless_still_written(self):
        journal = self.root / 'journal.json'
        self.addCleanup(keep_journal, None)
        self.assertEqual(keep_journal(journal), [])
        left, written, finished = (self.root / f'{name}{PART_SUFFIX}' for name in 'abc')
        movie = self.root / 'movie.mp4'
        for file in (left, written, movie):
            file.write_bytes(b'half')

        with writing(finished):
            pass
        self.assertEqual(json.loads(journal.read_text(encoding='UTF-8')), [])
        with writing(left), writing(written):
            killed = journal.read_text(encoding='UTF-8')
        # never anything else, whatever the file says
        journal.write_text(json.dumps([*json.loads(killed), str(movie)]), encoding='UTF-8')

        left_over = keep_journal(journal)
        self.assertEqual(left_over, [left, written])
        with writing(finished):  # killed again before they are deleted: still known
            self.assertEqual(len(json.loads(journal.read_text(encoding='UTF-8'))), 3)

        with mock.patch('namer.watchdog.STOPPING.wait', return_value=True):
            delete_abandoned_parts(left_over)
        self.assertTrue(left.exists())

        def wait(_):
            written.write_bytes(b'half and some more')
            return False

        with mock.patch('namer.watchdog.STOPPING.wait', wait):
            delete_abandoned_parts(left_over)
        self.assertEqual([file.exists() for file in (left, written, movie)], [False, True, True])
        self.assertEqual(json.loads(journal.read_text(encoding='UTF-8')), [])

    def test_damaged_or_unwritable_journal_stops_nothing(self):
        journal = self.root / 'journal.json'
        self.addCleanup(keep_journal, None)
        for content in ('', '[', '{"a": 1}', '[1]', 'null'):
            with self.subTest(content):
                journal.write_text(content, encoding='UTF-8')
                self.assertEqual(keep_journal(journal), [])
        keep_journal(self.root / 'missing' / 'journal.json')
        target = self.config.work_dir / 'movie.mp4'
        copy_whole(self.scene / 'movie.mp4', target)
        self.assertTrue(target.exists())

    def test_log_that_can_not_be_written(self):
        """
        The log is an extra, the movie beside it is done.
        """
        movie = self.scene / 'movie.mp4'
        with mock.patch('namer.command.gzip.compress', side_effect=OSError(errno.ENOSPC, 'full')):
            self.assertIsNone(write_log_file(movie, ComparisonResults([], None), self.config))
        self.assertEqual(self.content(self.scene), self.files)
        log = write_log_file(movie, ComparisonResults([], None), self.config)
        self.assertTrue(log and log.stat().st_size > 0)


if __name__ == '__main__':
    unittest.main()

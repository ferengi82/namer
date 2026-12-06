import tempfile
import unittest
from pathlib import Path
from unittest import mock

from namer.command import free_path, make_command, move_command_files
from namer.watchdog import return_work_dir_leftovers
from test.utils import sample_config


class MoveTest(unittest.TestCase):
    def test_free_path(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'Site - 2013-09-03 - Title #07.mp4'
            self.assertEqual(free_path(target), target)
            target.write_bytes(b'one')
            self.assertEqual(free_path(target).name, 'Site - 2013-09-03 - Title #07 (1).mp4')
            (Path(folder) / 'Site - 2013-09-03 - Title #07 (1).mp4').write_bytes(b'two')
            self.assertEqual(free_path(target).name, 'Site - 2013-09-03 - Title #07 (2).mp4')
            directory = Path(folder) / 'Pack.1080p'
            directory.mkdir()
            self.assertEqual(free_path(directory).name, 'Pack.1080p (1)')

    def test_moving_never_replaces_a_file_of_the_same_name(self):
        """
        2026-12-06: six scenes of one series shared a name; each moved over the one before in the work dir
        """
        with tempfile.TemporaryDirectory() as folder:
            config = sample_config()
            config.min_file_size = 0
            watch, work = Path(folder) / 'watch', Path(folder) / 'work'
            watch.mkdir()
            work.mkdir()
            name = 'Transsexual Roadtrip - 2013-09-03 - Big Titty Transsexuals #07.mp4'
            (work / name).write_bytes(b'in work')
            (watch / name).write_bytes(b'new')
            command = make_command(watch / name, config)
            moved = move_command_files(command, work)
            self.assertIsNotNone(moved)
            self.assertEqual((work / name).read_bytes(), b'in work')
            self.assertEqual(moved.target_movie_file.read_bytes(), b'new')
            self.assertNotEqual(moved.target_movie_file, work / name)

    def test_moving_a_directory_never_goes_into_one_of_the_same_name(self):
        with tempfile.TemporaryDirectory() as folder:
            config = sample_config()
            config.min_file_size = 0
            watch, work = Path(folder) / 'watch', Path(folder) / 'work'
            (watch / 'Scene.1080p').mkdir(parents=True)
            (work / 'Scene.1080p').mkdir(parents=True)
            (watch / 'Scene.1080p' / 'Site - 2022-01-01 - Title.mp4').write_bytes(b'new')
            (work / 'Scene.1080p' / 'Site - 2022-01-01 - Title.mp4').write_bytes(b'in work')
            command = make_command(watch / 'Scene.1080p', config)
            moved = move_command_files(command, work)
            self.assertIsNotNone(moved)
            self.assertEqual((work / 'Scene.1080p' / 'Site - 2022-01-01 - Title.mp4').read_bytes(), b'in work')
            self.assertEqual(moved.target_movie_file.read_bytes(), b'new')
            self.assertEqual(moved.target_directory.parent, work)


class WorkDirLeftoversTest(unittest.TestCase):
    def test_leftovers_go_back_to_the_watch_dir(self):
        """
        namer refused to start while the work dir held more than min_file_size: a restart loop
        """
        with tempfile.TemporaryDirectory() as folder:
            config = sample_config()
            config.watch_dir, config.work_dir = Path(folder) / 'watch', Path(folder) / 'work'
            config.watch_dir.mkdir()
            config.work_dir.mkdir()
            (config.work_dir / 'Site - 2022-01-01 - Title.mp4').write_bytes(b'one')
            (config.work_dir / 'Pack.1080p').mkdir()
            (config.work_dir / 'Pack.1080p' / 'Site - 2022-01-02 - Other.mp4').write_bytes(b'two')
            (config.work_dir / 'Same.mp4').write_bytes(b'left over')
            (config.watch_dir / 'Same.mp4').write_bytes(b'waiting')
            return_work_dir_leftovers(config)
            self.assertEqual(list(config.work_dir.iterdir()), [])
            self.assertEqual((config.watch_dir / 'Site - 2022-01-01 - Title.mp4').read_bytes(), b'one')
            self.assertEqual((config.watch_dir / 'Pack.1080p' / 'Site - 2022-01-02 - Other.mp4').read_bytes(), b'two')
            self.assertEqual((config.watch_dir / 'Same.mp4').read_bytes(), b'waiting')
            self.assertEqual((config.watch_dir / 'Same (1).mp4').read_bytes(), b'left over')


class MoveBufferTest(unittest.TestCase):
    def test_mutagen_moves_in_large_steps(self):
        import mutagen._util

        import namer.mutagen

        with mock.patch.object(namer.mutagen, '_move_bytes') as move:
            mutagen._util.move_bytes(None, 0, 10, 20)
        self.assertEqual(move.call_args.args[4], namer.mutagen.MOVE_BUFFER_BYTES)
        self.assertGreaterEqual(namer.mutagen.MOVE_BUFFER_BYTES, 16 * 1024 * 1024)

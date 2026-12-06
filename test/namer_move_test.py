import tempfile
import unittest
from pathlib import Path

from namer.command import free_path, make_command, move_command_files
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

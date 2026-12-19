import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from namer.command import free_path, make_command, move_command_files
import namer.watchdog
from namer.watchdog import MovieWatcher, handle, return_work_dir_leftovers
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


class FailedProcessingTest(unittest.TestCase):
    def test_a_file_whose_processing_raised_goes_to_the_failed_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            config = sample_config()
            config.min_file_size = 0
            config.work_dir, config.failed_dir = Path(folder) / 'work', Path(folder) / 'failed'
            config.work_dir.mkdir()
            config.failed_dir.mkdir()
            movie = config.work_dir / 'Site - 2022-01-01 - Title.mp4'
            movie.write_bytes(b'movie')
            command = make_command(movie, config)
            with mock.patch('namer.watchdog.process_file', side_effect=OSError('Network is unreachable')):
                handle(command)
            self.assertFalse(movie.exists())
            self.assertEqual((config.failed_dir / movie.name).read_bytes(), b'movie')

    def test_a_file_already_moved_on_stays_where_it_is(self):
        with tempfile.TemporaryDirectory() as folder:
            config = sample_config()
            config.min_file_size = 0
            config.work_dir, config.failed_dir = Path(folder) / 'work', Path(folder) / 'failed'
            config.work_dir.mkdir()
            config.failed_dir.mkdir()
            movie = config.work_dir / 'Site - 2022-01-01 - Title.mp4'
            movie.write_bytes(b'movie')
            command = make_command(movie, config)

            def moved_then_failed(cmd):
                movie.rename(Path(folder) / movie.name)
                raise OSError('tagging failed')

            with mock.patch('namer.watchdog.process_file', side_effect=moved_then_failed):
                handle(command)
            self.assertEqual(list(config.failed_dir.iterdir()), [])
            self.assertTrue((Path(folder) / movie.name).exists())


class TerminateTest(unittest.TestCase):
    def test_stopping_finishes_the_current_file_and_leaves_the_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            config = sample_config()
            config.min_file_size = 0
            config.web = False
            config.watch_dir, config.work_dir, config.failed_dir = (Path(folder) / name for name in ('watch', 'work', 'failed'))
            for path in (config.watch_dir, config.work_dir, config.failed_dir):
                path.mkdir()
            commands = []
            for number in range(3):
                movie = config.work_dir / f'Site - 2022-01-0{number + 1} - Title.mp4'
                movie.write_bytes(b'movie')
                commands.append(make_command(movie, config))

            handled, started = [], threading.Event()

            def slow(command):
                started.set()
                time.sleep(0.5)
                handled.append(command.input_file.name)

            watcher = MovieWatcher(config)
            with mock.patch('namer.watchdog.handle', side_effect=slow):
                watcher.start()
                for command in commands:
                    watcher.enqueue_work(command)
                self.assertTrue(started.wait(5))
                watcher.terminate()
                self.assertTrue(namer.watchdog.STOPPING.is_set())
                watcher.stop()
            self.assertEqual(handled, ['Site - 2022-01-01 - Title.mp4'])
            # the others wait in the work dir for the next start
            self.assertEqual(len(list(config.work_dir.iterdir())), 3)
            self.assertFalse(namer.watchdog.done_copying(config.work_dir / 'Site - 2022-01-02 - Title.mp4'))
            namer.watchdog.STOPPING.clear()

    @unittest.skipIf(sys.platform == 'win32', 'windows kills a process at once instead of sending SIGTERM')
    def test_sigterm_stops_namer_at_once_when_idle(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / 'run.py'
            script.write_text(
                f"""
import sys
from pathlib import Path
from loguru import logger
sys.path.insert(0, {str(Path(__file__).parent.parent)!r})
from test.utils import sample_config
from namer.watchdog import MovieWatcher
config = sample_config()
config.web = False
config.watch_dir, config.work_dir, config.failed_dir = (Path({folder!r}) / name for name in ('watch', 'work', 'failed'))
for path in (config.watch_dir, config.work_dir, config.failed_dir):
    path.mkdir()
logger.remove()
logger.add(sys.stdout, format='{{message}}')
print('ready', flush=True)
MovieWatcher(config).run()
print('exited', flush=True)
""",
                encoding='UTF-8',
            )
            process = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
            self.assertEqual(process.stdout.readline().strip(), 'ready')
            time.sleep(2)
            process.send_signal(signal.SIGTERM)
            out, _ = process.communicate(timeout=20)
            self.assertIn('Stopping: the file being processed is finished', out)
            self.assertIn('exited', out)
            self.assertEqual(process.returncode, 0)

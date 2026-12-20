"""
The retry queues thousands of movies that were not found before: a new one must not wait for all of them.
"""

import tempfile
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import patch

from namer.command import Command
from namer.watchdog import CommandQueue, MovieEventHandler, MovieWatcher, retry_failed
from test.utils import sample_config


def _command(name: str, retried: bool = False) -> Command:
    command = Command()
    command.input_file = Path(name)
    command.retried = retried
    return command


class QueueOrderTest(unittest.TestCase):
    def test_new_movies_before_retried_ones(self):
        queue = CommandQueue()
        self.assertIsInstance(queue, Queue)
        for command in (_command('old 1', True), _command('old 2', True), _command('new 1'), _command('old 3', True), _command('new 2')):
            queue.put(command)
        queue.put(None)  # the end stays the end
        self.assertEqual(queue.qsize(), 6)
        order = [queue.get() for _ in range(6)]
        self.assertEqual([command and command.input_file.name for command in order], ['new 1', 'new 2', 'old 1', 'old 2', 'old 3', None])

    def test_retried_movies_by_name(self):
        """
        Movies of one site are searched alike: one after the other, the answers are still in the cache.
        """
        queue = CommandQueue()
        for command in (_command('siteB 2', True), _command('SiteA 1', True), _command('z new'), _command('SiteB 1', True), _command('a new'), _command('siteA 2', True)):
            queue.put(command)
        queue.put(None)
        queue.put(_command('SiteA 3', True))
        order = [queue.get() for _ in range(8)]
        self.assertEqual([command and command.input_file.name for command in order], ['z new', 'a new', 'SiteA 1', 'siteA 2', 'SiteA 3', 'SiteB 1', 'siteB 2', None])

    def test_a_queued_movie_is_not_queued_again(self):
        """
        And the paths of those already waiting are not looked up for each new one: with 9,700 of them that took 40 minutes.
        """
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            config = sample_config()
            config.watch_dir = Path(tmpdir)
            watcher = MovieWatcher(config)
            queue = watcher._MovieWatcher__command_queue
            commands = [_command(str(number)) for number in range(50)]
            for number, command in enumerate(commands):
                command.target_movie_file = Path(tmpdir) / f'{number}.mp4'
            with patch.object(Command, 'get_command_target', autospec=True, side_effect=Command.get_command_target) as looked_up:
                for command in commands:
                    watcher.enqueue_work(command)
            self.assertLessEqual(looked_up.call_count, 2 * len(commands))

            again = _command('again')
            again.target_movie_file = commands[7].target_movie_file
            watcher.enqueue_work(again)
            self.assertEqual(queue.qsize(), 50)
            while queue.get() is not commands[7]:
                pass
            watcher.enqueue_work(again)  # being processed, it may be queued again
            self.assertIs(queue.queue[-1], again)

    def test_retried_movies_are_known_as_such(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            config = sample_config()
            config.min_file_size = 0
            for name in ('watch_dir', 'work_dir', 'failed_dir'):
                directory = Path(tmpdir).resolve() / name
                directory.mkdir()
                setattr(config, name, directory)
            (config.failed_dir / 'Site.22.01.01.Folder').mkdir()
            for name in ('Site.22.01.01.Folder/movie.mp4', 'Site.22.01.02.Old.mp4', 'Site.22.01.03.Same.mp4'):
                (config.failed_dir / name).write_bytes(b'x')
            (config.watch_dir / 'Site.22.01.03.Same.mp4').write_bytes(b'new')

            retry_failed(config)
            queued = []
            handler = MovieEventHandler(config, queued.append, Queue())
            for movie in sorted(config.watch_dir.rglob('*.mp4')):
                handler.prepare_file_for_processing(movie)
            self.assertEqual(
                {command.input_file.name: command.retried for command in queued},
                {'Site.22.01.01.Folder': True, 'Site.22.01.02.Old.mp4': True, 'Site.22.01.03.Same.mp4': False, 'Site.22.01.03.Same (1).mp4': True},
            )

            # the same name once more, this time a new movie
            (config.watch_dir / 'Site.22.01.02.Old.mp4').write_bytes(b'x')
            handler.prepare_file_for_processing(config.watch_dir / 'Site.22.01.02.Old.mp4')
            self.assertFalse(queued[-1].retried)


if __name__ == '__main__':
    unittest.main()

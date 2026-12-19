"""
The retry queues thousands of movies that were not found before: a new one must not wait for all of them.
"""

import tempfile
import unittest
from pathlib import Path
from queue import Queue

from namer.command import Command
from namer.watchdog import CommandQueue, MovieEventHandler, retry_failed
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

"""
A movie whose extension is missing in target_extensions stays in the watch dir for good: at least the log has to say so.
"""

import re
import tempfile
import unittest
from configparser import ConfigParser
from importlib import resources
from pathlib import Path
from queue import Queue
from unittest.mock import patch

from loguru import logger
from watchdog.events import FileCreatedEvent

from namer.command import VIDEO_EXTENSIONS
from namer.watchdog import MovieEventHandler, MovieWatcher
from test.utils import sample_config


class IgnoredFormatTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(folder.cleanup)
        self.config = sample_config()
        self.config.min_file_size = 1
        self.config.target_extensions = ['mp4', 'mkv']
        self.config.watch_dir = Path(folder.name).resolve()
        self.logged = []
        sink = logger.add(lambda message: self.logged.append(message.record['message']), level='WARNING')
        self.addCleanup(logger.remove, sink)

    def file(self, name: str, size: int = 2 * 1024 * 1024) -> Path:
        path = self.config.watch_dir / name
        path.parent.mkdir(exist_ok=True)
        with path.open('wb') as file:
            file.truncate(size)
        return path

    def warnings(self) -> list:
        return [message for message in self.logged if 'target_extensions' in message]

    def test_said_once_for_each_extension(self):
        handler = MovieEventHandler(self.config, lambda command: None, Queue())
        for name in ('one.ts', 'two.TS', 'folder/three.webm'):
            handler.on_any_event(FileCreatedEvent(str(self.file(name))))
        self.assertEqual(len(self.warnings()), 2)
        self.assertIn('one.ts', self.warnings()[0])
        self.assertIn('three.webm', self.warnings()[1])

    def test_not_for_other_files(self):
        handler = MovieEventHandler(self.config, lambda command: None, Queue())
        self.config.ignored_dir_regex = re.compile('skipped')
        for path in (self.file('script.ts', 100), self.file('picture.jpg'), self.file('archive.zip'), self.file('skipped/movie.ts'), self.config.watch_dir / 'gone.ts'):
            handler.on_any_event(FileCreatedEvent(str(path)))
        self.assertEqual(self.warnings(), [])

    def test_for_movies_already_there(self):
        self.file('old.ts')
        watcher = MovieWatcher(self.config)
        with patch('namer.watchdog.done_copying', return_value=True):
            watcher._MovieWatcher__take_up_existing_files()
        self.assertEqual(len(self.warnings()), 1)

    def test_movie_without_a_name(self):
        # '.mp4' is a hidden file without an extension
        handler = MovieEventHandler(self.config, lambda command: None, Queue())
        for path in (self.file('.mp4'), self.file('folder/.wmv'), self.file('.jpg'), self.file('.ts', 100)):
            handler.on_any_event(FileCreatedEvent(str(path)))
        nameless = [message for message in self.logged if 'no name' in message]
        self.assertEqual(len(nameless), 2)
        self.assertIn('.mp4', nameless[0])
        self.assertIn('.wmv', nameless[1])
        self.assertEqual(self.warnings(), [])

    def test_every_format_of_the_default_config_is_known(self):
        default = ConfigParser()
        default.read_string(resources.files('namer').joinpath('namer.cfg.default').read_text(encoding='UTF-8'))
        self.assertEqual(set(default['namer']['target_extensions'].split(',')) ^ VIDEO_EXTENSIONS, set())


if __name__ == '__main__':
    unittest.main()

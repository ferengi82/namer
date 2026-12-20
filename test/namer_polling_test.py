"""
Looking for new movies must cost little, however many files stay in the watch dir.
"""

import os
import platform
import tempfile
import time
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import patch

from watchdog.events import FileCreatedEvent
from watchdog.observers.api import ObservedWatch
from watchdog.utils import dirsnapshot
from watchdog.utils.dirsnapshot import DirectorySnapshot

from namer.watchdog import NoticingEmitter


@unittest.skipUnless(platform.system() == 'Linux' and dirsnapshot.is_statx_available(), 'only Linux asks for it file by file')
class PollingTest(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.dir = Path(temp_dir.name).resolve()
        (self.dir / 'pack').mkdir()
        self.files = [self.dir / 'pack' / f'{number}.mp4' for number in range(5)]
        for file in self.files:
            file.write_bytes(b'movie')

        time.sleep(0.05)  # so that later changes have another time
        self.events = Queue()
        self.emitter = NoticingEmitter(self.events, ObservedWatch(str(self.dir), recursive=True), timeout=0.01)
        self.emitter.start = lambda: None
        self.emitter.on_thread_start()

    def scan(self):
        """the files whose time of creation was asked for, and the events"""
        with patch.object(dirsnapshot, 'get_statx_birthtime_ns', wraps=dirsnapshot.get_statx_birthtime_ns) as asked:
            self.emitter.queue_events(0.01)
        events = []
        while not self.events.empty():
            events.append(self.events.get()[0])
        return sorted(Path(call.args[0]).name for call in asked.call_args_list), events

    def test_time_of_creation_is_asked_once(self):
        for _ in range(3):
            self.assertEqual(self.scan(), ([], []))

    def test_asked_again_for_new_and_changed_files(self):
        new = self.dir / 'pack' / 'new.mp4'
        new.write_bytes(b'movie')
        self.files[1].write_bytes(b'another movie')
        asked, events = self.scan()
        self.assertEqual(asked, ['1.mp4', 'new.mp4', 'pack'])
        self.assertEqual([event.src_path for event in events if isinstance(event, FileCreatedEvent)], [str(new)])
        self.assertEqual(self.scan(), ([], []))

    def test_file_replaced_under_the_same_inode_is_new(self):
        # file systems hand out a freed inode again at once
        self.files[2].write_bytes(b'another movie')
        inode = os.stat(self.files[2]).st_ino
        real = dirsnapshot.get_statx_birthtime_ns
        with patch.object(dirsnapshot, 'get_statx_birthtime_ns', lambda path, **kwargs: real(path, **kwargs) + (os.stat(path).st_ino == inode)):
            self.emitter.queue_events(0.01)
        events = [self.events.get()[0] for _ in range(self.events.qsize())]
        self.assertEqual([event.src_path for event in events if isinstance(event, FileCreatedEvent)], [str(self.files[2])])

    def test_same_times_as_the_library(self):
        self.scan()
        snapshot, plain = self.emitter._snapshot, DirectorySnapshot(str(self.dir))
        self.assertEqual(snapshot.paths, plain.paths)
        for path in plain.paths:
            self.assertIsNotNone(plain.birthtime(path))
            self.assertEqual(snapshot.birthtime(path), plain.birthtime(path))


if __name__ == '__main__':
    unittest.main()

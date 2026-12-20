"""
Folders with several movies: namer handles a folder as one scene, so all movies but one would be lost.
"""

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

from loguru import logger

from namer import namer as namer_module
from namer.command import is_interesting_movie, is_pack, make_command
from namer.namer import process_file
from namer.watchdog import MovieWatcher, create_watcher, retry_failed
from test import utils
from test.utils import Wait, environment, new_ea, sample_config


def pack_config():
    config = sample_config()
    config.prefer_dir_name_if_available = True
    config.del_other_files = True
    return config


def add_second_movie(folder: Path) -> Path:
    second = folder / 'sub' / 'second.mp4'
    second.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(next(folder.glob('*.mp4')), second)
    return second


def sized_files(directory: Path, sizes: dict) -> Path:
    for name, size in sizes.items():
        file = directory / name
        file.parent.mkdir(parents=True, exist_ok=True)
        with open(file, 'wb') as out:
            out.truncate(size)
    return directory


class PackTest(unittest.TestCase):
    """
    No movie of a pack may be deleted or moved away from the others.
    """

    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def test_movies_of_ignored_formats_are_not_deleted(self):
        """
        Formats missing in target_extensions were not counted: one mp4 beside them passed for the only movie, and with
        del_other_files the others were deleted.
        """
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            config.target_extensions = ['mp4', 'mkv']
            config.min_file_size = 0
            movie = new_ea(config.work_dir).get_file()
            pack = movie.parent
            others = [pack / 'second.ts', pack / 'third.webm', pack / '.mp4']
            for other in others:
                shutil.copy(movie, other)
            process_file(make_command(pack, config))
            left = sorted(file.name for file in config.work_dir.parent.rglob('*') if file.name in ('second.ts', 'third.webm', '.mp4'))
            self.assertEqual(left, ['.mp4', 'second.ts', 'third.webm'])
            pack = config.failed_dir / pack.name
            movie, others = pack / movie.name, [pack / other.name for other in others]
            self.assertTrue(is_pack(pack, config))

            for other in others[:2]:
                other.unlink()
            self.assertTrue(is_pack(pack, config))
            others[2].unlink()

            # neither a small sample nor a script is a movie
            config.min_file_size = movie.stat().st_size / 1024 / 1024 / 2
            (pack / 'script.ts').write_text('const a = 1')
            self.assertFalse(is_pack(pack, config))

    def test_watchdog_leaves_pack_in_watch_dir(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.watch_dir, post_stem=' pack').get_file()
            second = add_second_movie(first.parent)
            single = new_ea(config.watch_dir, use_dir=False).get_file()
            with create_watcher(config) as watcher:
                Wait().seconds(60).checking(1).until(lambda: len(list(config.dest_dir.rglob('*.mp4'))) > 0 and not list(config.work_dir.iterdir())).is_true()
                watcher.stop()
            self.assertFalse(single.exists())
            self.assertTrue(first.is_file())
            self.assertTrue(second.is_file())
            self.assertEqual(len(list(config.dest_dir.rglob('*.mp4'))), 1)

    def test_retry_leaves_pack_in_failed_dir(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.failed_dir, post_stem=' pack').get_file()
            second = add_second_movie(first.parent)
            single = new_ea(config.failed_dir, use_dir=False).get_file()
            retry_failed(config)
            self.assertTrue(first.is_file())
            self.assertTrue(second.is_file())
            self.assertEqual([file.name for file in config.watch_dir.iterdir()], [single.name])

    def test_processing_moves_whole_pack_to_failed_dir(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.work_dir).get_file()
            second = add_second_movie(first.parent)
            command = make_command(first.parent, config, is_auto=False)
            self.assertIsNone(process_file(command))
            for file in (first, second):
                self.assertTrue((config.failed_dir / file.relative_to(config.work_dir)).is_file())
            self.assertEqual(list(config.dest_dir.rglob('*.mp4')), [])
            self.assertEqual(list(config.work_dir.iterdir()), [])

    def test_movie_arriving_while_processing_is_kept(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.work_dir).get_file()
            command = make_command(first.parent, config)
            real_match = namer_module.match
            second = []

            def match_while_copying(*args, **kwargs):
                second.append(add_second_movie(first.parent))
                return real_match(*args, **kwargs)

            with patch.object(namer_module, 'match', match_while_copying):
                self.assertIsNone(process_file(command))
            for file in (first, second[0]):
                self.assertTrue((config.failed_dir / file.relative_to(config.work_dir)).is_file())
            self.assertEqual(list(config.dest_dir.rglob('*.mp4')), [])

    def test_small_sample_does_not_make_a_pack(self):
        with environment(pack_config()) as (_temp_dir, _tpdb, config):
            first = new_ea(config.work_dir, mp4_file_name='Big_Buck_Bunny_720_10s_2MB_h264.mp4').get_file()
            config.min_file_size = 1
            (first.parent / 'sample.mp4').write_bytes(b'0' * 1000)
            process_file(make_command(first.parent, config))
            self.assertEqual(len(list(config.dest_dir.rglob('*.mp4'))), 1)
            self.assertEqual(list(config.failed_dir.iterdir()), [])

    def test_named_sample_does_not_make_a_pack(self):
        for name in ('Sample/site.mp4', 'site.sample.mp4', 'sample-site.mkv'):
            with self.subTest(name=name), environment(pack_config()) as (temp_dir, _tpdb, config):
                self.assertFalse(is_pack(sized_files(temp_dir / 'dir', {'site.mp4': 2000, name: 60}), config))

    def test_large_or_unnamed_second_movie_makes_a_pack(self):
        for name, size in (('Sample/site.mp4', 1900), ('samples.girl.mp4', 60), ('other.mp4', 60)):
            with self.subTest(name=name), environment(pack_config()) as (temp_dir, _tpdb, config):
                self.assertTrue(is_pack(sized_files(temp_dir / 'dir', {'site.mp4': 2000, name: size}), config))

    def test_pack_folder_called_sample_is_still_a_pack(self):
        with environment(pack_config()) as (temp_dir, _tpdb, config):
            self.assertTrue(is_pack(sized_files(temp_dir / 'sample pack', {'a.mp4': 2000, 'b.mp4': 60}), config))

    def test_several_movies_beside_samples_make_a_pack(self):
        with environment(pack_config()) as (temp_dir, _tpdb, config):
            self.assertTrue(is_pack(sized_files(temp_dir / 'dir', {'a.mp4': 2000, 'b.mp4': 100, 'Sample/a.mp4': 60}), config))


class StartWithPacksTest(unittest.TestCase):
    """At the start every file in the watch dir is looked at: 59 packs with 1,300 movies took namer-usenet two minutes"""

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

    def _movie(self, *parts: str):
        movie = self.dir.joinpath('watch', *parts)
        movie.parent.mkdir(parents=True, exist_ok=True)
        movie.write_bytes(b'0' * 1000)
        os.utime(movie, (time.time() - 3600,) * 2)

    def test_each_pack_is_judged_once(self):
        for number in range(6):
            self._movie('Some.PACK', 'part', f'movie{number}.mp4')
        self._movie('Site.22.01.01.Title', 'title.mp4')
        self._movie('Site.22.01.02.Other.mp4')
        taken, judged = [], []
        watcher = MovieWatcher(self.config)
        with mock.patch('namer.watchdog.handle', lambda command: taken.append(command.input_file.name)), mock.patch('namer.watchdog.is_pack', side_effect=lambda directory, config: judged.append(directory) or is_pack(directory, config)):
            watcher.start()
            watcher.stop()
        self.assertEqual(sorted(taken), ['Site.22.01.01.Title', 'Site.22.01.02.Other.mp4'])
        self.assertEqual(judged.count(self.dir / 'watch' / 'Some.PACK'), 1)
        self.assertEqual(len(list((self.dir / 'watch' / 'Some.PACK' / 'part').iterdir())), 6)

    def test_other_files_are_told_by_their_name(self):
        picture = mock.Mock(suffix='.JPG')
        self.assertFalse(is_interesting_movie(picture, self.config))
        picture.exists.assert_not_called()
        picture.stat.assert_not_called()


if __name__ == '__main__':
    unittest.main()

"""
Tagging happens at the destination, there is no other copy of the movie then: it must survive whatever happens.
"""

import errno
import hashlib
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from loguru import logger
from mutagen.mp4 import MP4
from PIL import Image

from namer.comparison_results import LookedUpFileInfo
from namer.mutagen import update_mp4_file
from test import utils
from test.utils import sample_config


def _picture_and_sound(movie: Path) -> str:
    result = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(movie), '-map', '0:V', '-map', '0:a', '-c', 'copy', '-f', 'md5', '-'], capture_output=True, text=True, check=True)
    return result.stdout + result.stderr


class SafeTaggingTest(unittest.TestCase):
    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.config = sample_config()
        self.config.language = None
        self.poster = self.root / 'poster.png'
        Image.frombytes('RGB', (300, 300), os.urandom(270_000)).save(self.poster)

    def movie(self, *flags: str) -> Path:
        movie = self.root / 'movie.mp4'
        inputs = ['-f', 'lavfi', '-i', 'testsrc2=s=320x240:r=25:d=4', '-f', 'lavfi', '-i', 'sine=d=4']
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', *inputs, '-c:v', 'libx264', '-c:a', 'aac', *flags, str(movie)], check=True)
        return movie

    def tag(self, movie: Path, name: str = 'Name'):
        info = LookedUpFileInfo()
        info.name, info.site, info.date, info.performers = name, 'Site', '2022-01-01', []
        update_mp4_file(movie, info, self.poster, None, self.config)

    def test_all_kinds_of_mp4_keep_picture_and_sound(self):
        kinds = {'index in front': ['+faststart'], 'index at the end': ['+write_colr'], 'fragmented': ['+frag_keyframe+empty_moov'], 'with a segment index': ['+dash+global_sidx']}
        for kind, flags in kinds.items():
            with self.subTest(kind):
                movie = self.movie('-movflags', *flags)
                before = _picture_and_sound(movie)
                for name in ('First', 'Second'):
                    self.tag(movie, name)
                    self.assertEqual(_picture_and_sound(movie), before)
                    tags = MP4(movie)
                    self.assertEqual(tags['\xa9nam'], [name])
                    self.assertEqual(bytes(tags['covr'][0]), self.poster.read_bytes())
                self.assertEqual(sorted(file.name for file in self.root.iterdir()), ['movie.mp4', 'poster.png'])

    def test_index_stays_in_front(self):
        movie = self.movie('-movflags', '+faststart')
        self.tag(movie)
        data = movie.read_bytes()
        self.assertLess(data.index(b'moov'), data.index(b'mdat'))

    def test_failure_while_writing_leaves_the_movie_as_it_was(self):
        movie = self.movie('-movflags', '+faststart')
        before = hashlib.sha256(movie.read_bytes()).hexdigest()
        with mock.patch('namer.mutagen.shutil.copyfileobj', side_effect=OSError(5, 'Input/output error')) as copy:
            self.tag(movie)
        copy.assert_called_once()
        self.assertEqual(hashlib.sha256(movie.read_bytes()).hexdigest(), before)
        self.assertEqual(sorted(file.name for file in self.root.iterdir()), ['movie.mp4', 'poster.png'])

    def test_tagged_again_without_writing_the_whole_movie(self):
        movie = self.movie('-movflags', '+faststart')
        self.tag(movie)
        with mock.patch('namer.mutagen.shutil.copyfileobj') as copy:
            self.tag(movie, 'Other')
        copy.assert_not_called()
        self.assertEqual(MP4(movie)['\xa9nam'], ['Other'])

    def test_tagged_in_place_without_room_for_a_second_copy(self):
        movie = self.movie('-movflags', '+faststart')
        before = _picture_and_sound(movie)
        with mock.patch('namer.mutagen.shutil.disk_usage', return_value=mock.Mock(free=1000)), mock.patch('namer.mutagen.shutil.copyfileobj') as copy:
            self.tag(movie)
        copy.assert_not_called()
        self.assertEqual(_picture_and_sound(movie), before)
        self.assertEqual(MP4(movie)['\xa9nam'], ['Name'])

    def test_tagged_in_place_if_the_disk_turns_out_to_be_full(self):
        """
        A pool of disks (mergerfs) reports the free space of all of them, the one written to may be full.
        """
        movie = self.movie('-movflags', '+faststart')
        before = _picture_and_sound(movie)
        with mock.patch('namer.mutagen.shutil.copyfileobj', side_effect=OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))) as copy:
            self.tag(movie)
        copy.assert_called_once()
        self.assertEqual(_picture_and_sound(movie), before)
        self.assertEqual(MP4(movie)['\xa9nam'], ['Name'])
        self.assertEqual(sorted(file.name for file in self.root.iterdir()), ['movie.mp4', 'poster.png'])

    def _tag_as_large_movie(self, copy_file_range, block: int = 65536) -> list:
        movie = self.movie('-movflags', '+faststart')
        before, calls = _picture_and_sound(movie), []

        def record(source, target, count, offset_src, offset_dst):
            calls.append((count, offset_src, offset_dst))
            return copy_file_range(source, target, count, offset_src, offset_dst)

        with mock.patch('namer.mutagen.LARGE_MOVIE', 0), mock.patch('namer.mutagen._block_size', return_value=block), mock.patch('namer.mutagen.os.copy_file_range', record, create=True):
            self.tag(movie)
        self.assertEqual(_picture_and_sound(movie), before)
        self.assertEqual(MP4(movie)['\xa9nam'], ['Name'])
        self.assertEqual(sorted(file.name for file in self.root.iterdir()), ['movie.mp4', 'poster.png'])
        return calls

    @staticmethod
    def _copy(source, target, count, offset_src, offset_dst) -> int:
        # like the real one it leaves the positions alone, else the buffers of the files would be at the wrong place
        positions = [(file, os.lseek(file, 0, os.SEEK_CUR)) for file in (source, target)]
        os.lseek(source, offset_src, os.SEEK_SET)
        os.lseek(target, offset_dst, os.SEEK_SET)
        written = os.write(target, os.read(source, count))
        for file, position in positions:
            os.lseek(file, position, os.SEEK_SET)
        return written

    def test_movie_data_moves_by_whole_blocks(self):
        """Only then can the file system (zfs, btrfs, xfs) take the blocks over instead of writing them again."""
        with mock.patch('namer.mutagen.shutil.copyfileobj', side_effect=AssertionError('copied')):
            calls = self._tag_as_large_movie(self._copy)
        self.assertTrue(calls)
        for _, offset_src, offset_dst in calls:
            self.assertEqual((offset_src % 65536, offset_dst % 65536), (0, 0))
            self.assertGreater(offset_dst, offset_src)

    def test_movie_is_copied_where_blocks_can_not_be_taken_over(self):
        def refuse(*_):
            raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))

        def stop_after_the_first(source, target, count, offset_src, offset_dst):
            if len(done):
                return 0
            done.append(True)
            return self._copy(source, target, 65536, offset_src, offset_dst)

        done = []
        self._tag_as_large_movie(refuse)
        self._tag_as_large_movie(stop_after_the_first)

    def test_blocks_that_differ_leave_the_movie_as_it_was(self):
        movie = self.movie('-movflags', '+faststart')
        before = hashlib.sha256(movie.read_bytes()).hexdigest()

        def zeros(source, target, count, offset_src, offset_dst):
            count = min(count, os.fstat(source).st_size - offset_src)
            os.lseek(target, offset_dst, os.SEEK_SET)
            return os.write(target, bytes(count))

        with mock.patch('namer.mutagen.LARGE_MOVIE', 0), mock.patch('namer.mutagen._block_size', return_value=4096), mock.patch('namer.mutagen.os.copy_file_range', zeros, create=True):
            self.tag(movie)
        self.assertEqual(hashlib.sha256(movie.read_bytes()).hexdigest(), before)
        self.assertEqual(sorted(file.name for file in self.root.iterdir()), ['movie.mp4', 'poster.png'])

    def test_time_of_change_is_that_of_tagging(self):
        movie = self.movie('-movflags', '+faststart')
        os.utime(movie, (1_000_000_000, 1_000_000_000))
        self.tag(movie)
        self.assertGreater(movie.stat().st_mtime, time.time() - 600)

    @unittest.skipIf(os.name == 'nt', 'no such permissions on Windows')
    def test_permissions_are_kept(self):
        movie = self.movie('-movflags', '+faststart')
        movie.chmod(0o640)
        self.tag(movie)
        self.assertEqual(movie.stat().st_mode & 0o777, 0o640)


if __name__ == '__main__':
    unittest.main()

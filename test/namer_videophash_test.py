"""
Test namer_videophash.py
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
from loguru import logger

from namer.videophash import imagehash
from namer.videophash.videophash import VideoPerceptualHash
from namer.videophash.videophashstash import StashVideoPerceptualHash
from test import utils
from test.utils import sample_config


class UnitTestAsTheDefaultExecution(unittest.TestCase):
    """
    Always test first.
    """

    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    config = sample_config()
    __generator = VideoPerceptualHash(config.ffmpeg)
    __stash_generator = StashVideoPerceptualHash()

    def test_get_phash(self):
        """
        Test phash calculation.
        """
        expected_phash = imagehash.hex_to_hash('88982eebd3552d9c')
        expected_oshash = 'ae547a6b1d8488bc'
        expected_duration = 30

        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            temp_dir = Path(tmpdir)
            shutil.copytree(Path(__file__).resolve().parent, temp_dir / 'test')
            file = temp_dir / 'test' / 'Site.22.01.01.painful.pun.XXX.720p.xpost.mp4'
            res = self.__generator.get_hashes(file)

            self.assertIsNotNone(res)
            if res:
                self.assertEqual(res.phash, expected_phash)
                self.assertEqual(res.oshash, expected_oshash)
                self.assertEqual(res.duration, expected_duration)

    @pytest.mark.skipif(sys.platform == 'win32', reason='needs shell scripts')
    def test_stash_phash_with_any_ffmpeg(self):
        """
        videohashes refuses an ffmpeg on the path built without certain options (Homebrew's), it has to be used anyway.
        """
        source = Path(__file__).resolve().parent / 'Site.22.01.01.painful.pun.XXX.720p.xpost.mp4'
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            for tool in ('ffmpeg', 'ffprobe'):
                script = Path(tmpdir) / tool
                # called without a job it tells its build options: none of those asked for
                script.write_text(f'#!/bin/sh\nif [ $# -eq 0 ]; then echo "{tool} version 9.1"; exit 1; fi\nexec "{shutil.which(tool)}" "$@"\n', encoding='UTF-8')
                script.chmod(0o755)
            # no way out: a download must not hide a failure
            with patch.dict(os.environ, {'PATH': tmpdir, 'HTTPS_PROXY': 'http://127.0.0.1:9'}):
                res = StashVideoPerceptualHash().get_hashes(source)

        self.assertIsNotNone(res)
        if res:
            self.assertEqual(res.phash, imagehash.hex_to_hash('88982eebd3552d9c'))

    def test_get_stash_phash(self):
        """
        Test phash calculation.
        """
        expected_phash = imagehash.hex_to_hash('88982eebd3552d9c')
        expected_oshash = 'ae547a6b1d8488bc'
        expected_duration = 30

        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            temp_dir = Path(tmpdir)
            shutil.copytree(Path(__file__).resolve().parent, temp_dir / 'test')
            file = temp_dir / 'test' / 'Site.22.01.01.painful.pun.XXX.720p.xpost.mp4'
            res = self.__stash_generator.get_hashes(file)

            self.assertIsNotNone(res)
            if res:
                self.assertEqual(res.phash, expected_phash)
                self.assertEqual(res.oshash, expected_oshash)
                self.assertEqual(res.duration, expected_duration)


if __name__ == '__main__':
    unittest.main()

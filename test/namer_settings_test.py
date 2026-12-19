"""
Settings written a little differently must work or be refused with their name, not be ignored.
"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from loguru import logger

from namer.command import is_interesting_movie
from namer.configuration_utils import default_config, verify_configuration
from namer.ffmpeg import FFMpeg
from namer.name_formatter import PartialFormatter
from test import utils

DEFAULT = Path(__file__).resolve().parent.parent / 'namer' / 'namer.cfg.default'


class SettingsTest(unittest.TestCase):
    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def config(self, **settings: str):
        text = DEFAULT.read_text(encoding='UTF-8')
        for name in ('watch_dir', 'work_dir', 'failed_dir', 'dest_dir'):
            (self.root / name).mkdir(exist_ok=True)
            settings[name] = str(self.root / name)
        for name, value in settings.items():
            text, count = re.subn(rf'^{name} *=.*$', lambda _, line=f'{name} = {value}': line, text, flags=re.M)
            self.assertEqual(count, 1, name)
        file = self.root / 'namer.cfg'
        file.write_text(text, encoding='UTF-8')
        return default_config(file)

    def test_extensions(self):
        for value in ('.mp4, MKV', 'mp4,mkv,', 'mp4; .mkv', ' mp4 , mkv '):
            with self.subTest(value):
                config = self.config(target_extensions=value, min_file_size='0')
                config.min_file_size = 0
                self.assertEqual(config.target_extensions, ['mp4', 'mkv'])
                for name, expected in {'a.mp4': True, 'b.MKV': True, 'README': False, 'c.txt': False}.items():
                    file = self.root / name
                    file.write_bytes(b'x')
                    self.assertEqual(is_interesting_movie(file, config), expected, name)

    def test_yes_and_no(self):
        for value, expected in {'True': True, 'true': True, 'yes': True, 'On': True, '1': True, 'False': False, 'no': False, 'off': False, '0': False}.items():
            with self.subTest(value):
                self.assertIs(self.config(enabled_tagging=value).enabled_tagging, expected)

    def test_error_names_the_setting(self):
        for name, value in {'min_file_size': '300MB', 'port': 'abc', 'site_abbreviations': 'bex', 'ignored_dir_regex': '(['}.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, name):
                self.config(**{name: value})

    def test_unusable_settings_are_refused_at_the_start(self):
        self.assertTrue(verify_configuration(self.config(), PartialFormatter()))
        for name, value in {'name_parser': '([', 'set_file_permissions': '999', 'set_dir_permissions': '888', 'inplace_name': '{site', 'new_relative_path_name': '{site'}.items():
            with self.subTest(name, value=value):
                self.assertFalse(verify_configuration(self.config(**{name: value}), PartialFormatter()))
        for value in ('{_site}{_unknown}.{_ext}', '{_site}{_sep}{_name}'):
            with self.subTest(value):
                self.assertFalse(verify_configuration(self.config(name_parser=value), PartialFormatter()))


class LanguageTest(unittest.TestCase):
    def movie(self, *tracks) -> Path:
        folder = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(folder.cleanup)
        args = ['-f', 'lavfi', '-i', 'testsrc=s=320x240:d=1', '-map', '0']
        for number, (language, default) in enumerate(tracks):
            args[4:4] = ['-f', 'lavfi', '-i', 'sine=d=1']
            args += ['-map', str(number + 1), f'-metadata:s:a:{number}', f'language={language}', f'-disposition:a:{number}', 'default' if default else '0']
        movie = Path(folder.name) / 'movie.mkv'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *args, '-c:v', 'libx264', '-c:a', 'aac', str(movie)], check=True)
        return movie

    def test_names_of_a_language(self):
        for tag in ('ger', 'deu', 'de', 'de-DE'):
            movie = self.movie(('eng', True), (tag, False))
            for wanted in ('ger', 'deu', 'de', 'GER'):
                with self.subTest(tag, wanted=wanted):
                    self.assertEqual(FFMpeg().get_audio_stream_for_lang(movie, wanted), 1)
            self.assertEqual(FFMpeg().get_audio_stream_for_lang(movie, 'fre'), -1)

    def test_more_than_one_default(self):
        movie = self.movie(('eng', True), ('ger', True))
        self.assertEqual(FFMpeg().get_audio_stream_for_lang(movie, 'ger'), 1)
        self.assertEqual(FFMpeg().get_audio_stream_for_lang(movie, 'eng'), 0)

    def test_default_of_the_language_stays(self):
        movie = self.movie(('eng', False), ('eng', True), ('ger', False))
        self.assertEqual(FFMpeg().get_audio_stream_for_lang(movie, 'eng'), -1)


if __name__ == '__main__':
    unittest.main()

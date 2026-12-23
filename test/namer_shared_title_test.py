"""
Several scenes of one site, date and title (the parts of a movie): performers and scene number tell their files apart.
"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional
from unittest.mock import patch

from namer.command import make_command, move_to_final_location
from namer.comparison_results import LookedUpFileInfo, Performer
from namer.metadataapi import label_if_title_is_shared
from namer.videophash import return_perceptual_hash
from test.namer_same_name_test import _probe
from test.utils import sample_config


def scene(number: Optional[str] = '38769', performers: Optional[List[Performer]] = None) -> LookedUpFileInfo:
    info = LookedUpFileInfo()
    info.uuid, info.site, info.date, info.name, info.external_id = 'scenes/1159755', "Devil's Film", '2012-06-12', 'A Title #03', number
    info.performers = [Performer('Mr Pete', 'Male'), Performer('Diana Prince', 'Female')] if performers is None else performers
    return info


def entry(number, title: str = 'A Title #03', date: str = '2012-06-12', site: Optional[str] = "Devil's Film") -> dict:
    return {'_id': 1, 'external_id': number, 'title': title, 'date': date, 'site': {'name': site} if site else None}


class LabelTest(unittest.TestCase):
    def label(self, info: LookedUpFileInfo, *entries: dict, answer: Optional[str] = None) -> Optional[str]:
        text = json.dumps({'data': list(entries)}) if answer is None else answer
        with patch('namer.metadataapi.Http.request', return_value=SimpleNamespace(ok=True, text=text, status_code=200)) as self.asked:
            label_if_title_is_shared(info, sample_config())
        return info.scene_label

    def test_another_scene_of_that_title(self):
        self.assertEqual(self.label(scene(), entry('38769'), entry(38768, 'A title 03')), 'Diana Prince [38769]')
        self.asked.assert_called_once()

    def test_nothing_else_is_labelled(self):
        for name, other in {'itself': entry(38769), 'title': entry('1', 'A Title #04'), 'date': entry('1', date='2012-06-13'), 'site': entry('1', site='Fame Digital'), 'no site': entry('1', site=None), 'no number': entry(None)}.items():
            with self.subTest(name):
                self.assertIsNone(self.label(scene(), entry('38769'), other))

        for answer in ('', '{}', '{"data": null}', 'no json'):
            with self.subTest(answer):
                self.assertIsNone(self.label(scene(), answer=answer))

    def test_not_asked_without_number_or_for_movies(self):
        movie = scene()
        movie.uuid = 'movies/1'
        for info in (movie, scene(number=None)):
            self.assertIsNone(self.label(info, entry('38768')))
            self.asked.assert_not_called()

    def test_performers(self):
        cases = {
            'Mr Pete [38769]': [Performer('Mr Pete', 'Male')],
            '[38769]': [],
            'A, B, C [38769]': [Performer(name, 'Female') for name in ('A', 'B', 'C', 'D')],
        }
        for label, performers in cases.items():
            info = scene(performers=performers)
            info.name = 'Some Title'
            info.label_scene()
            self.assertEqual(info.scene_label, label)

        named = scene()
        named.name = 'Diana Prince: a title'
        named.label_scene()
        self.assertEqual(named.scene_label, '[38769]')

    def test_file_name(self):
        info, config = scene(), sample_config()
        template = '{full_site} - {date} - {name} [WEBDL-{resolution}]'
        info.resolution = 1080
        self.assertEqual(info.new_file_name(template, config), "Devil's Film - 2012-06-12 - A Title #03 [WEBDL-1080p]")
        info.label_scene()
        self.assertEqual(info.new_file_name(template, config), "Devil's Film - 2012-06-12 - A Title #03 - Diana Prince [38769] [WEBDL-1080p]")
        self.assertEqual(info.name, 'A Title #03')


class UnlabelledCopyTest(unittest.TestCase):
    """The file in the archive got its name before the scenes were labelled"""

    PHASHES: Dict[str, Optional[str]] = {'1347 1080': '0123456789abcdef', '1348 720': '0123456789abcdee', '1346 720': 'fedcba9876543210', '1345 720': None, '900 720': '0123456789abcdef'}
    OLD, NEW = 'A Title #03.mp4', 'A Title #03 - Diana Prince [38769].mp4'

    def arrive(self, old: str, new: str, preserve: bool = False, known: bool = True):
        config = sample_config()
        config.min_file_size, config.preserve_duplicates, config.max_desired_resolutions = 0, preserve, -1
        config.new_relative_path_name = '{name}.{ext}'

        def phash(file: Path, _config=None):
            found = self.PHASHES[file.read_text()]
            return return_perceptual_hash(1347, found, 'a' * 16) if found else None

        with tempfile.TemporaryDirectory() as temp, patch.object(type(config.ffmpeg), 'ffprobe', side_effect=_probe), patch('namer.namer.calculate_phash', side_effect=phash):
            config.work_dir, config.dest_dir = Path(temp).resolve() / 'work', Path(temp).resolve() / 'dest'
            config.work_dir.mkdir()
            config.dest_dir.mkdir()
            (config.dest_dir / self.OLD).write_text(old)
            file = config.work_dir / 'Site.22.01.03.Title.mp4'
            file.write_text(new)
            command = make_command(file, config)
            command.parsed_file.hashes = phash(file) if known else None
            info = scene()
            info.original_parsed_filename = command.parsed_file
            info.label_scene()
            result = move_to_final_location(command, info)
            self.assertTrue(result.target_movie_file.is_file())
            return result.kept_existing, {file.name: file.read_text() for file in config.dest_dir.iterdir()}

    def test_the_better_copy_stays_with_the_new_name(self):
        self.assertEqual(self.arrive('1348 720', '1347 1080'), (False, {self.NEW: '1347 1080'}))
        self.assertEqual(self.arrive('1347 1080', '1348 720'), (True, {self.NEW: '1347 1080'}))

    def test_all_else_is_kept(self):
        for old in ('1346 720', '1345 720', '900 720'):
            with self.subTest(old):
                self.assertEqual(self.arrive(old, '1347 1080'), (False, {self.OLD: old, self.NEW: '1347 1080'}))

        both = {self.OLD: '1348 720', self.NEW: '1347 1080'}
        self.assertEqual(self.arrive('1348 720', '1347 1080', known=False), (False, both))
        self.assertEqual(self.arrive('1348 720', '1347 1080', preserve=True), (False, both))


if __name__ == '__main__':
    unittest.main()

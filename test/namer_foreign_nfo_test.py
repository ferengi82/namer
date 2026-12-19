"""
.nfo files that are no movie xml, and texts an xml file cannot hold.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.dom.minidom import parseString

from namer.comparison_results import LookedUpFileInfo, Performer
from namer.moviexml import parse_movie_xml_file, write_movie_xml_file
from namer.mutagen import _xml
from namer.namer import dir_with_sub_dirs_to_process, get_local_metadata_if_requested
from test.utils import sample_config


def scene(description: str = 'text') -> LookedUpFileInfo:
    info = LookedUpFileInfo()
    info.name = 'Name'
    info.site = 'Site'
    info.date = '2022-01-01'
    info.description = description
    info.source_url = 'https://example.com/a?b=1&c=2'
    info.uuid = 'scenes/1'
    info.tags = ['Anal', 'Blonde']
    info.performers = [Performer('Some One')]
    return info


class ForeignNfo(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def test_release_notes_are_not_read_as_a_movie(self):
        for name, content in (('text', b'R\xe9lease by GROUP \xb0\xb1\xb2'), ('empty', b''), ('url', b'https://example.com/scene'), ('other', b'<a><b></a>')):
            with self.subTest(name):
                (self.dir / 'movie.nfo').write_bytes(content)
                self.assertIsNone(get_local_metadata_if_requested(self.dir / 'movie.mp4'))

    def test_xml_in_its_own_encoding(self):
        xml = '<?xml version="1.0" encoding="ISO-8859-1"?><movie><title>Café</title></movie>'
        (self.dir / 'movie.nfo').write_bytes(xml.encode('ISO-8859-1'))
        self.assertEqual(get_local_metadata_if_requested(self.dir / 'movie.mp4').name, 'Café')

    def test_one_movie_does_not_end_the_run(self):
        for name in ('a.mp4', 'b.mp4', 'c.mp4'):
            (self.dir / name).write_bytes(b'x')
        seen = []

        def process(command):
            seen.append(command.input_file.name)
            if command.input_file.name == 'b.mp4':
                raise OSError('broken')

        config = sample_config()
        config.min_file_size = 0
        with patch('namer.namer.process_file', process):
            dir_with_sub_dirs_to_process(self.dir, config)
        self.assertEqual(seen, ['a.mp4', 'b.mp4', 'c.mp4'])


class TextsForXml(unittest.TestCase):
    def test_control_characters(self):
        for char in '\x00\x0b\x1f\ufffe\ud800':
            with self.subTest(repr(char)):
                xml = write_movie_xml_file(scene(f'one{char}two\nthree 😀'), sample_config())
                movie = parseString(xml.encode('UTF-8'))
                self.assertEqual(movie.getElementsByTagName('plot')[0].firstChild.data, 'onetwo\nthree 😀')
                self.assertEqual(_xml(f'one{char}two & three'), 'onetwo &amp; three')

    def test_unknown_ids_stay_empty(self):
        info = scene()
        info.uuid = None
        info.guid = None
        self.assertNotIn('None', write_movie_xml_file(info, sample_config()))

    def test_tags_and_source_survive(self):
        for genres in (True, False):
            with self.subTest(genres=genres), tempfile.TemporaryDirectory(prefix='test') as temp:
                config = sample_config()
                config.enable_metadataapi_genres = genres
                file = Path(temp) / 'movie.nfo'
                file.write_text(write_movie_xml_file(scene(), config), encoding='UTF-8')
                info = parse_movie_xml_file(file)
                self.assertEqual(info.tags, ['Anal', 'Blonde'])
                self.assertEqual(info.source_url, 'https://example.com/a?b=1&c=2')


if __name__ == '__main__':
    unittest.main()

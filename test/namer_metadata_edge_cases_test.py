"""
Metadata as it comes in practice: empty values, long titles, unusual images, several phash candidates.
"""

import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest import mock

import orjson
from loguru import logger
from PIL import Image

import namer.metadataapi as metadataapi
from namer.comparison_results import ComparisonResult, LookedUpFileInfo, Performer
from namer.fileinfo import parse_file_name
from namer.moviexml import parse_movie_xml_file, write_movie_xml_file
from namer.videophash import PerceptualHash, imagehash
from test.utils import sample_config


def _info(name: str = 'Title') -> LookedUpFileInfo:
    info = LookedUpFileInfo()
    info.site, info.date, info.name, info.uuid, info.performers = 'Site', '2022-01-03', name, f'scenes/{name}', []
    return info


def _result(name: str, name_match: float, site: bool, date: bool, distance) -> ComparisonResult:
    return ComparisonResult(name=name, name_match=name_match, site_match=site, date_match=date, name_parts=None, looked_up=_info(name), phash_distance=distance, phash_duration=None if distance is None else True)


class MetadataEdgeCasesTest(unittest.TestCase):
    def _best(self, *results: ComparisonResult):
        config = sample_config()
        parts = parse_file_name('Site.22.01.03.Title.mp4', config)
        with mock.patch.object(metadataapi, '__metadata_api_lookup', return_value=list(results)), mock.patch.object(metadataapi, 'get_complete_metadataapi_net_fileinfo', return_value=None):
            found = metadataapi.match(parts, config).get_match()
        return found.looked_up.name if found else None

    def test_exact_phash_beats_similar_phash(self):
        exact, similar = _result('exact', 20, False, False, 0), _result('similar', 60, True, False, 5)
        self.assertEqual(self._best(similar, exact), 'exact')
        self.assertEqual(self._best(exact, similar), 'exact')

    def test_name_match_beats_similar_phash(self):
        named, similar = _result('named', 96, True, True, None), _result('similar', 90, True, True, 1)
        self.assertEqual(self._best(similar, named), 'named')

    def test_two_different_matches_stay_undecided(self):
        self.assertIsNone(self._best(_result('named', 96, True, True, None), _result('exact', 20, False, False, 0)))

    def _asked(self, file_name: str, phash: bool) -> list:
        config = sample_config()
        known = PerceptualHash()
        known.duration, known.phash, known.oshash = 100, imagehash.hex_to_hash('8001020304050607'), '0' * 16
        answer = mock.Mock(ok=False, status_code=404, text='', content=b'{}', headers={})
        with mock.patch.object(metadataapi.Http, 'request', return_value=answer) as request:
            metadataapi.match(parse_file_name(file_name, config), config, phash=known if phash else None)
        return [call.args[1].rpartition('/')[2] for call in request.call_args_list]

    def test_no_search_is_sent_twice(self):
        for name, phash, expected in (('Site.22.01.03.Title.mp4', False, 8), ('Site.22.01.03.Title.mp4', True, 10), ('Site.22.01.03..mp4', True, 6)):
            with self.subTest(name, phash=phash):
                asked = self._asked(name, phash)
                self.assertEqual(len(asked), expected)
                self.assertEqual(len(set(asked)), expected)

    def test_nothing_to_search_for(self):
        """
        Without any term ThePornDB answers with its latest scenes, and the sites of each were asked for as well.
        """
        self.assertEqual(self._asked('a.mp4', False), [])
        self.assertEqual(self._asked('a.mp4', True), ['scenes?hash=8001020304050607&hashType=PHASH', 'movies?hash=8001020304050607&hashType=PHASH'])

    def test_unusual_dates_and_separators(self):
        config = sample_config()
        for name, expected in {
            'Site.22.01.03.mp4': ('Site', '2022-01-03', None),
            'Site.22.13.03.Bad.Month.mp4': ('Site', None, 'Bad Month'),
            'Site.22.02.30.No.Such.Day.mp4': ('Site', None, 'No Such Day'),
            'Site.99.12.31.Old.mp4': ('Site', '1999-12-31', 'Old'),
            'Site.1999.12.31.Old.mp4': ('Site', '1999-12-31', 'Old'),
            'Site_2022_01_03_Some_Title.mp4': ('Site', '2022-01-03', 'Some Title'),
            'Site_22.01.03_Some_Title.mp4': ('Site', '2022-01-03', 'Some Title'),
            'Site.22.01.03.Some_Title.mp4': ('Site', '2022-01-03', 'Some_Title'),
            'Site.22.01.03.Title.mp4': ('Site', '2022-01-03', 'Title'),
        }.items():
            with self.subTest(name):
                parts = parse_file_name(name, config)
                self.assertEqual((parts.site, parts.date, parts.name), expected)
                self.assertEqual((parts.source_file_name, parts.extension), (name, 'mp4'))

    def test_own_nfo_can_be_read(self):
        config = sample_config()
        for description, poster in (('Plot', 'http://host/poster.png'), (None, None)):
            info = _info()
            info.description, info.poster_url = description, poster
            info.performers = [Performer('Some One')]
            with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
                nfo = Path(tmpdir) / 'movie.nfo'
                nfo.write_text(write_movie_xml_file(info, config), encoding='UTF-8')
                read = parse_movie_xml_file(nfo)
            self.assertEqual((read.name, read.site, read.date, read.description, read.poster_url), ('Title', 'Site', '2022-01-03', description, poster))
            self.assertEqual([performer.name for performer in read.performers], ['Some One'])

    def test_minimal_nfo(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            nfo = Path(tmpdir) / 'movie.nfo'
            nfo.write_text('<movie><title>Title</title></movie>', encoding='UTF-8')
            read = parse_movie_xml_file(nfo)
        self.assertEqual((read.name, read.site, read.poster_url, read.tags), ('Title', None, None, []))

    def test_long_names_fit_into_the_file_system(self):
        config = sample_config()
        for title in ('A very long title ' * 20, '\u9577\u3044\u984c\u540d' * 40):
            info = _info(title)
            info.original_parsed_filename = parse_file_name('Site.22.01.03.Title.mp4', config)
            names = set()
            for infix in ('(0)', '(1)'):
                name = Path(info.new_file_name('{site} - {date} - {name}/{site} - {date} - {name}.{ext}', config, infix))
                names.add(name.name)
                self.assertEqual(name.suffix, '.mp4')
                with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
                    target = Path(tmpdir) / name
                    target.parent.mkdir()
                    # the movie and what namer puts beside it
                    for file in (target, target.with_name(target.stem + '_namer.json.gz'), target.with_name(target.stem + '-background.jpeg')):
                        file.write_bytes(b'0')
            self.assertEqual(len(names), 2)

    def test_short_names_stay_as_they_are(self):
        config = sample_config()
        info = _info('Vol. 2 of the Title')
        info.original_parsed_filename = parse_file_name('Site.22.01.03.Title.mp4', config)
        self.assertEqual(info.new_file_name('{site} - {date} - {name}.{ext}', config), 'Site - 2022-01-03 - Vol. 2 of the Title.mp4')

    def test_images_of_any_mode_become_jpeg(self):
        config = sample_config()
        config.image_format = 'jpeg'
        for mode in ('RGB', 'RGBA', 'P', 'LA', 'L', 'I;16'):
            with self.subTest(mode), tempfile.TemporaryDirectory(prefix='test') as tmpdir:
                data = BytesIO()
                Image.new(mode, (20, 10)).save(data, 'png')
                with mock.patch.object(metadataapi, '__download_bytes', return_value=data.getvalue()):
                    file = metadataapi.get_image(f'http://host/{mode}.png', '-poster', Path(tmpdir) / 'movie.mp4', config)
                self.assertIsNotNone(file)
                if file:
                    with Image.open(file) as image:
                        self.assertEqual((image.format, image.size), ('JPEG', (20, 10)))

    def test_print_colours_become_png(self):
        data = BytesIO()
        Image.new('CMYK', (20, 10)).save(data, 'jpeg')
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir, mock.patch.object(metadataapi, '__download_bytes', return_value=data.getvalue()):
            file = metadataapi.get_image('http://host/cmyk.jpg', '-poster', Path(tmpdir) / 'movie.mp4', sample_config())
            self.assertIsNotNone(file)
            if file:
                with Image.open(file) as image:
                    self.assertEqual(image.format, 'PNG')

    def test_damaged_image_is_not_kept(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            with mock.patch.object(metadataapi, '__download_bytes', return_value=b'<html>not found</html>'):
                self.assertIsNone(metadataapi.get_image('http://host/broken.png', '-poster', Path(tmpdir) / 'movie.mp4', sample_config()))
            self.assertEqual(list(Path(tmpdir).iterdir()), [])


class MatchLogTest(unittest.TestCase):
    def test_results_that_do_not_fit_are_not_logged(self):
        """
        Two thirds of the lines of a real log were 'Match was 0.00', 137,000 in two hours.
        """
        weight, lines = getattr(metadataapi, '__match_weight'), []
        scene = LookedUpFileInfo()
        scene.site, scene.date, scene.name = 'Site', '2022-01-01', 'Title'
        handler = logger.add(lines.append, level='DEBUG', format='{message}')
        try:
            self.assertEqual(weight(ComparisonResult('Other', 20.0, False, False, None, scene, None, None)), 0)
            self.assertEqual(lines, [])
            self.assertEqual(weight(ComparisonResult('Title', 90.0, True, True, None, scene, 0, None)), 1290)
            self.assertIn('Match was 1290.00 for Title', ''.join(lines))
        finally:
            logger.remove(handler)


class NamelessTest(unittest.TestCase):
    def test_performers_and_tags_without_a_name(self):
        """
        The scene was found, and then the movie could not be named.
        """
        config = sample_config()
        data = orjson.loads((Path(__file__).parent / 'ea.json').read_bytes())['data'][0]
        performer = data['performers'][0]
        performer['parent'] = {**(performer.get('parent') or {}), 'name': None}
        data['tags'] = [{'name': None}, {'name': 'VR'}]
        name_parts = parse_file_name('Site.22.01.01.Title.mp4', config)
        scene = getattr(metadataapi, '__json_to_fileinfo')(data, 'https://api/scenes?parse=x', '', name_parts, config)
        self.assertEqual(scene.performers[0].name, performer['name'])
        self.assertEqual(scene.tags, ['VR'])
        self.assertIn(performer['name'], scene.new_file_name('{name} - {all_performers}.{ext}', config))


if __name__ == '__main__':
    unittest.main()

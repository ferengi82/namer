"""
What is assigned automatically: one scene entered twice, the same scene at several studios, a nearly exact phash.
"""

import unittest
from itertools import permutations
from typing import Optional, Sequence
from unittest.mock import patch

import orjson

from namer import metadataapi
from namer.comparison_results import ComparisonResult, ComparisonResults, LookedUpFileInfo, SceneType
from namer.configuration_utils import default_config
from namer.fileinfo import parse_file_name
from namer.videophash import return_perceptual_hash
from test.utils import sample_config

STUDIOS = ('assfactory', 'julesjordan', 'manuelferrara')
TITLE = 'Anal Sex with a Beauty in POV'


def entry(uuid: str, site: str, title: str = TITLE, date: Optional[str] = '2019-03-21', duration: Optional[int] = 2498, distance: Optional[int] = 0, kind: SceneType = SceneType.SCENE, **named) -> ComparisonResult:
    looked_up = LookedUpFileInfo()
    looked_up.uuid, looked_up.site, looked_up.name, looked_up.date, looked_up.duration, looked_up.type = uuid, site, title, date, duration, kind
    values = {'name_match': 30.0, 'site_match': False, 'date_match': False, **named}
    return ComparisonResult(name=title, name_parts=None, looked_up=looked_up, phash_distance=distance, phash_duration=None if distance is None else True, **values)


class Choice(unittest.TestCase):
    def found(self, *results: ComparisonResult, name: str = 'movie_4k.mp4', duration: Optional[int] = 2498, studios: Sequence[str] = STUDIOS) -> Optional[str]:
        info = parse_file_name(name, sample_config())
        info.hashes = return_perceptual_hash(duration, '8001020304050607', 'a' * 16) if duration else None
        found = set()
        for order in permutations(results):
            match = ComparisonResults(sorted(order, key=lambda result: not result.is_match()), info, studios).get_match()
            found.add(match.looked_up.uuid if match else None)
        self.assertEqual(len(found), 1, 'the order of the results must not matter')
        return found.pop()


class EnteredTwice(Choice):
    def test_same_studio_and_date(self):
        self.assertEqual(self.found(entry('1', 'Site'), entry('2', 'Site', title=TITLE.upper() + '!')), '1')
        self.assertEqual(self.found(entry('1', 'Site', duration=None), entry('2', 'Site')), '2')
        self.assertIsNotNone(self.found(entry('1', 'Site', duration=2400), entry('2', 'Site', duration=2400)))

    def test_found_by_name(self):
        by_name = {'distance': None, 'name_match': 100.0, 'site_match': True, 'date_match': True}
        self.assertEqual(self.found(entry('1', 'Site', **by_name), entry('2', 'Site', **by_name)), '1')
        self.assertEqual(self.found(entry('mf', 'Manuel Ferrara', **by_name), entry('jj', 'Jules Jordan', **by_name)), 'jj')

    def test_parts_of_a_movie_found_by_name(self):
        # one title and one date, but other performers: 68 of 179 movies taken for entered twice at first
        by_name = {'distance': None, 'name_match': 100.0, 'site_match': True, 'date_match': True}
        for site in ('Site', 'Jules Jordan'):
            self.assertIsNone(self.found(entry('1', 'Site', duration=None, **by_name), entry('2', site, duration=None, **by_name)))
            self.assertIsNone(self.found(entry('1', 'Site', duration=2400, **by_name), entry('2', site, duration=None, **by_name)))
            self.assertIsNone(self.found(entry('1', 'Site', duration=2400, **by_name), entry('2', site, duration=2400, **by_name)))

    def test_left_to_the_user(self):
        first = entry('1', 'Site')
        self.assertIsNone(self.found(first, entry('2', 'Other Site')))
        self.assertIsNone(self.found(first, entry('2', 'Site', date='2020-01-01')))
        self.assertIsNone(self.found(first, entry('2', 'Site', title='Another One')))
        self.assertIsNone(self.found(first, entry('2', 'Site', kind=SceneType.MOVIE)))
        self.assertIsNone(self.found(entry('1', 'Site', title=''), entry('2', 'Site', title='')))
        self.assertIsNone(self.found(entry('1', 'Site', date=None), entry('2', 'Site', date=None)))

    def test_parts_of_one_name(self):
        self.assertIsNone(self.found(entry('1', 'Site', duration=1000), entry('2', 'Site', duration=1500)))
        self.assertEqual(self.found(entry('1', 'Site', duration=1000), entry('2', 'Site')), '2')

    def test_another_scene_matches_too(self):
        twins = entry('1', 'Site'), entry('2', 'Site')
        self.assertIsNone(self.found(*twins, entry('3', 'Other Site', title='Another One')))
        self.assertEqual(self.found(*twins, entry('3', 'Other Site', title='Another One', duration=900)), '1')


class PreferredStudio(Choice):
    def test_the_first_of_the_list(self):
        jules, manuel, factory = entry('jj', 'Jules Jordan'), entry('mf', 'Manuel Ferrara'), entry('af', 'The Ass Factory')
        self.assertEqual(self.found(jules, manuel), 'jj')
        self.assertEqual(self.found(jules, factory), 'af')
        self.assertEqual(self.found(jules, manuel, factory), 'af')
        self.assertEqual(self.found(manuel, entry('x', 'Unlisted')), 'mf')
        self.assertEqual(self.found(jules, manuel, studios=['Manuel-Ferrara', 'Jules Jordan']), 'mf')
        self.assertIsNone(self.found(jules, manuel, studios=[]))

    def test_whatever_file_name_and_runtime_say(self):
        named = {'name_match': 100.0, 'site_match': True, 'date_match': True}
        self.assertEqual(self.found(entry('jj', 'Jules Jordan'), entry('mf', 'Manuel Ferrara', **named)), 'jj')
        self.assertEqual(self.found(entry('jj', 'Jules Jordan', duration=2476), entry('mf', 'Manuel Ferrara')), 'jj')
        self.assertEqual(self.found(entry('jj', 'Jules Jordan', date='2020-04-28'), entry('mf', 'Manuel Ferrara')), 'jj')

    def test_entered_twice_there(self):
        self.assertEqual(self.found(entry('1', 'Jules Jordan', duration=2489), entry('2', 'Jules Jordan', duration=2489), entry('mf', 'Manuel Ferrara')), '1')
        self.assertIsNone(self.found(entry('1', 'Jules Jordan', date='2018-01-01'), entry('2', 'Jules Jordan'), entry('mf', 'Manuel Ferrara')))

    def test_only_for_the_same_scene(self):
        self.assertIsNone(self.found(entry('jj', 'Jules Jordan', title='Another One'), entry('mf', 'Manuel Ferrara')))
        self.assertEqual(self.found(entry('jj', 'Jules Jordan', title='Another One', duration=900), entry('mf', 'Manuel Ferrara')), 'mf')
        self.assertEqual(self.found(entry('jj', 'Jules Jordan', distance=4), entry('mf', 'Manuel Ferrara')), 'mf')

    def test_setting(self):
        self.assertEqual([studio.replace(' ', '') for studio in default_config().preferred_studios], ['theassfactory', 'julesjordan', 'manuelferrara'])
        self.assertIn('preferred_studios', str(default_config()))


class NearlyExact(Choice):
    NAME = 'Some MegaPACK_Anal Sex with a Beauty in POV.mp4'

    def test_phash_runtime_and_title(self):
        self.assertEqual(self.found(entry('1', 'Site', distance=2), name=self.NAME), '1')
        self.assertEqual(self.found(entry('1', 'Site', distance=8, duration=2500), name=self.NAME), '1')
        self.assertEqual(self.found(entry('1', 'Site', distance=2, title="A Wife's Day, Pt. 3"), name='x - A.Wifes.Day.Pt.3.mp4'), '1')

    def test_each_of_them_is_needed(self):
        self.assertIsNone(self.found(entry('1', 'Site', distance=10), name=self.NAME))
        self.assertIsNone(self.found(entry('1', 'Site', distance=None), name=self.NAME))
        self.assertIsNone(self.found(entry('1', 'Site', distance=2, duration=2501), name=self.NAME))
        self.assertIsNone(self.found(entry('1', 'Site', distance=2, duration=None), name=self.NAME))
        self.assertIsNone(self.found(entry('1', 'Site', distance=2), name=self.NAME, duration=None))
        self.assertIsNone(self.found(entry('1', 'Site', distance=2), name='movie_4k.mp4'))

    def test_the_title_has_to_tell_something(self):
        self.assertIsNone(self.found(entry('1', 'Site', distance=2, title='Beauty'), name=self.NAME))
        self.assertIsNone(self.found(entry('1', 'Site', distance=2, title=TITLE + ' Part 2'), name='Anal Sex with a Beauty in POV Part 1.mp4'))

    def test_only_one_scene(self):
        near = entry('1', 'Site', distance=2)
        self.assertIsNone(self.found(near, entry('2', 'Site', distance=6, title='Another One'), name=self.NAME))
        self.assertIsNone(self.found(near, entry('2', 'Site', distance=6, title='Another One', duration=None), name=self.NAME))
        self.assertEqual(self.found(near, entry('2', 'Site', distance=6, title='Another One', duration=900), name=self.NAME), '1')
        self.assertEqual(self.found(near, entry('2', 'Site', distance=4), name=self.NAME), '1')
        self.assertEqual(self.found(entry('mf', 'Manuel Ferrara', distance=2), entry('jj', 'Jules Jordan', distance=4), name=self.NAME), 'jj')

    def test_never_against_an_exact_match(self):
        others = entry('2', 'Site', title='Another One', duration=900), entry('3', 'Site', title='And Another', duration=800)
        self.assertIsNone(self.found(entry('1', 'Site', distance=2), *others, name=self.NAME))

    def test_the_scene_is_looked_up(self):
        scene = {'id': '7', '_id': '7', 'title': TITLE, 'type': 'Scene', 'slug': 'a', 'description': '', 'date': '2019-03-21', 'duration': 2498, 'url': '', 'site': {'name': 'Site', 'parent_id': None, 'network_id': None}, 'performers': [], 'hashes': [{'hash': '8001020304050604', 'type': 'PHASH', 'duration': 2498}]}
        asked = []

        def answer(url, *_, **__):
            asked.append(url)
            return orjson.dumps({'data': {**scene, 'tags': [{'name': 'complete'}]} if '/scenes/7' in url else [scene]}).decode()

        with patch.object(metadataapi, '__request_response_json_object', side_effect=answer):
            info = parse_file_name(self.NAME, sample_config())
            info.hashes = return_perceptual_hash(2498, '8001020304050607', 'a' * 16)
            found = metadataapi.match(info, sample_config(), phash=info.hashes)
        self.assertEqual(found.get_match().looked_up.tags, ['complete'])
        self.assertEqual(len([url for url in asked if '/scenes/7' in url]), 1)


if __name__ == '__main__':
    unittest.main()

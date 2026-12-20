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
        self.assertEqual([studio.replace(' ', '') for studio in default_config().preferred_studios], ['theassfactory', 'julesjordan', 'manuelferrara', 'analized', 'dtfsluts', 'jamesdeen', 'onlyprince'])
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
        others = entry('2', 'Site', title='Another One', duration=2400), entry('3', 'Site', title='And Another', duration=2600)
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


class AsTheFileNameSays(Choice):
    """Studio, date, title and runtime fit one entry, the exact phash is at another studio's entry of the same scene"""

    NAME = "Peter North - 2015-09-15 - Don't Tell Her I Like That #05.mp4"
    TITLE = "Don't Tell Her I Like That #05"
    SAYS = {'title': TITLE, 'date': '2015-09-15', 'distance': None, 'name_match': 100.0, 'site_match': True, 'date_match': True}

    def test_phash_at_another_studio(self):
        named, other = entry('pn', 'Peter North', **self.SAYS), entry('fd', 'Fame Digital', title=self.TITLE + ', Scene #04', date='2015-08-17')
        self.assertEqual(self.found(named, other, name=self.NAME), 'pn')
        self.assertEqual(self.found(named, other, entry('np', 'North Pole', title=self.TITLE, date='2015-08-17'), name=self.NAME), 'pn')
        self.assertEqual(self.found(named, other, entry('x', 'Elsewhere', title='Another One', duration=900), name=self.NAME), 'pn')

    def test_other_parts_of_the_movie(self):
        parts = [entry(str(number), 'Peter North', **{**self.SAYS, 'duration': 600 + 100 * number}) for number in range(3)]
        self.assertEqual(self.found(entry('pn', 'Peter North', **self.SAYS), entry('fd', 'Fame Digital', title=self.TITLE), *parts, name=self.NAME), 'pn')

    def test_parts_of_almost_the_same_runtime(self):
        # '40 More Fucking MILFs' has parts of 421 and 422 seconds: two movies went to one of them
        parts = [entry(str(number), 'Peter North', **{**self.SAYS, 'duration': duration}) for number, duration in enumerate((2497, 2498, 900))]
        self.assertIsNone(self.found(*parts, name=self.NAME))
        self.assertIsNone(self.found(*parts, entry('fd', 'Fame Digital', title=self.TITLE, date='2015-08-17'), name=self.NAME))

    def test_more_words_in_the_file_name(self):
        named = entry('pn', 'Peter North', **{**self.SAYS, 'name_match': 90.0})
        self.assertEqual(self.found(named, name=self.NAME.replace('.mp4', ' Lolly Ink.mp4')), 'pn')
        self.assertEqual(self.found(named, entry('2', 'Peter North', **{**self.SAYS, 'name_match': 90.0}), name=self.NAME.replace('.mp4', ' Lolly Ink.mp4')), '2')

    def test_preferred_studio_goes_first(self):
        named = entry('pn', 'Peter North', **self.SAYS)
        self.assertEqual(self.found(named, entry('jj', 'Jules Jordan', title=self.TITLE, date='2015-08-17'), name=self.NAME), 'jj')
        self.assertEqual(self.found(entry('jj', 'Jules Jordan', **self.SAYS), entry('mf', 'Manuel Ferrara', title=self.TITLE, date='2015-08-17'), name=self.NAME), 'jj')

    def test_left_to_the_user(self):
        named = entry('pn', 'Peter North', **self.SAYS)
        for title in ('Another One', "Don't Tell Her I Like That #06"):
            self.assertIsNone(self.found(named, entry('fd', 'Fame Digital', title=title), name=self.NAME), title)
            self.assertIsNone(self.found(named, entry('fd', 'Fame Digital', title=title), entry('np', 'North Pole', title=self.TITLE, date='2015-08-17'), name=self.NAME), title)

    def test_each_of_them_is_needed(self):
        other = entry('fd', 'Fame Digital', title=self.TITLE, date='2015-08-17', duration=2400)
        for change in ({'site_match': False}, {'date_match': False}, {'duration': 2300}, {'duration': None}, {'title': 'Quite Another Title'}):
            self.assertNotEqual(self.found(entry('pn', 'Peter North', **{**self.SAYS, 'name_match': 90.0, **change}), name=self.NAME), 'pn', change)
            self.assertNotEqual(self.found(entry('pn', 'Peter North', **{**self.SAYS, 'name_match': 90.0, **change}), other, name=self.NAME), 'pn', change)
        self.assertIsNone(self.found(entry('pn', 'Peter North', **{**self.SAYS, 'name_match': 90.0}), name="Don't Tell Her I Like That #05.mp4"))


class StudiosOfJamesDeen(Choice):
    def test_order(self):
        studios = default_config().preferred_studios
        order = ['Analized', 'DTF Sluts', 'James Deen', 'Only Prince', 'Homemade Anal Whores']
        for number, better in enumerate(order):
            for worse in order[number + 1 :]:
                with self.subTest(better=better, worse=worse):
                    self.assertEqual(self.found(entry('better', better), entry('worse', worse), studios=studios), 'better')
        self.assertEqual(self.found(entry('com', 'Analized.com'), entry('jd', 'James Deen'), studios=studios), 'com')


class WrongPhashAtTheEntry(Choice):
    """'Alina Lopez - OnlyFans ... .mkv' (912 s) became 'Bimbo Fucking Mood' (1980 s, Maddie Perez): someone had sent its phash there"""

    def test_other_runtime_and_title(self):
        for duration in (1980, 9000):
            self.assertIsNone(self.found(entry('1', 'Site', duration=duration), duration=912))
        self.assertIsNone(self.found(entry('1', 'Site', title='Gangland Super Gang Bang #03', duration=1928), name='Other - 2011-06-05 - Gangland #78.mp4', duration=2750))

    def test_one_of_them_fits(self):
        self.assertEqual(self.found(entry('1', 'Site', duration=1980), duration=None), '1')
        self.assertEqual(self.found(entry('1', 'Site', duration=None), duration=912), '1')
        self.assertEqual(self.found(entry('1', 'Site', duration=2400)), '1')
        self.assertEqual(self.found(entry('1', 'Site', duration=100), duration=50), '1')
        self.assertEqual(self.found(entry('1', 'Site', duration=1980), name=f'{TITLE}.mp4', duration=912), '1')
        self.assertEqual(self.found(entry('1', 'Site', duration=1980, name_match=100.0, site_match=True, date_match=True), duration=912), '1')

    def test_it_does_not_block_another_entry(self):
        wrong = entry('1', 'Site', title='Quite Another One', duration=9000)
        self.assertEqual(self.found(wrong, entry('2', 'Other Site')), '2')
        self.assertEqual(self.found(wrong, entry('2', 'Other Site', distance=2), name=f'{TITLE}.mp4'), '2')

    def test_preferred_studio_stays_preferred(self):
        self.assertEqual(self.found(entry('jj', 'Jules Jordan', duration=1000), entry('mf', 'Manuel Ferrara')), 'jj')


if __name__ == '__main__':
    unittest.main()

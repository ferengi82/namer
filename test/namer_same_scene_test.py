"""
One scene that ThePornDB knows under several sites, each entry with the exact phash of the file.
"""

import unittest
from typing import Optional

from namer.comparison_results import ComparisonResult, ComparisonResults, LookedUpFileInfo, SceneType


def entry(site: str, site_match: bool, name: str = 'A Scene', date: str = '2020-01-02', distance: Optional[int] = 0, kind: SceneType = SceneType.SCENE, name_match: float = 50.0, date_match: bool = True) -> ComparisonResult:
    looked_up = LookedUpFileInfo()
    looked_up.uuid = f'scenes/{site}-{name}-{date}'
    looked_up.site = site
    looked_up.name = name
    looked_up.date = date
    looked_up.type = kind
    return ComparisonResult(name=name, name_match=name_match, site_match=site_match, date_match=date_match, name_parts=None, looked_up=looked_up, phash_distance=distance, phash_duration=True)


class SameSceneOnSeveralSites(unittest.TestCase):
    def found(self, *results: ComparisonResult) -> Optional[str]:
        match = ComparisonResults(list(results), None).get_match()
        return match.looked_up.site if match else None

    def test_site_of_the_file_name_decides(self):
        self.assertEqual(self.found(entry('Evil Angel', True), entry('LeWood', False)), 'Evil Angel')
        self.assertEqual(self.found(entry('LeWood', False), entry('Evil Angel', True, name='a scene!')), 'Evil Angel')

    def test_undecided_without_exactly_one_site(self):
        self.assertIsNone(self.found(entry('Evil Angel', False), entry('LeWood', False)))
        self.assertIsNone(self.found(entry('Evil Angel', True), entry('LeWood', True)))

    def test_undecided_when_it_is_not_the_same_scene(self):
        self.assertIsNone(self.found(entry('Evil Angel', True), entry('LeWood', False, name='Another Scene')))
        self.assertIsNone(self.found(entry('Evil Angel', True), entry('LeWood', False, date='2021-01-02')))
        self.assertIsNone(self.found(entry('Evil Angel', True), entry('LeWood', False, kind=SceneType.MOVIE)))
        self.assertIsNone(self.found(entry('Evil Angel', True, name=''), entry('LeWood', False, name='')))

    def test_a_similar_phash_is_no_match_and_changes_nothing(self):
        self.assertEqual(self.found(entry('Evil Angel', True), entry('LeWood', False, name='Another Scene', distance=4)), 'Evil Angel')


class PhashOfAnotherScene(unittest.TestCase):
    """ThePornDB lists the phash of some movies under an unrelated scene as well: site and title in the file name decide"""

    def found(self, *results: ComparisonResult) -> Optional[str]:
        match = ComparisonResults(list(results), None).get_match()
        return match.looked_up.name if match else None

    def test_site_and_title_of_the_file_name_decide(self):
        named = entry('VR Bangers', True, name='Named', name_match=95.0, date_match=False)
        other = entry('DDF Network VR', False, name='Other', name_match=25.7, date_match=False)
        self.assertEqual(self.found(named, other), 'Named')
        self.assertEqual(self.found(other, named), 'Named')
        self.assertEqual(self.found(named, entry('VR Bangers', True, name='Other', name_match=40.0, date_match=False)), 'Named')

    def test_a_similar_title_needs_the_date_as_well(self):
        other = entry('LeWood', False, name='Other', name_match=90.0, date_match=False)
        self.assertIsNone(self.found(entry('Evil Angel', True, name='Named', name_match=90.0, date_match=False), other))
        self.assertEqual(self.found(entry('Evil Angel', True, name='Named', name_match=90.0), other), 'Named')

    def test_undecided_when_the_file_name_contradicts(self):
        named = entry('Tushy Raw', True, name='Named', name_match=100.0, date_match=False)
        self.assertIsNone(self.found(named, entry('Tushy Raw', True, name='Of that date', name_match=40.0)))
        self.assertIsNone(self.found(named, entry('Tushy Raw', True, name='Too', name_match=92.0, date_match=False)))
        self.assertIsNone(self.found(entry('Site', False, name='Named', name_match=100.0), entry('Other', False, name='Other', name_match=40.0)))
        self.assertIsNone(self.found(entry('Site', True, name='Named', name_match=80.0), entry('Other', False, name='Other', name_match=40.0)))

    def test_a_match_by_name_alone_stays_undecided(self):
        self.assertIsNone(self.found(entry('Site', True, name='Named', name_match=90.0), entry('Site', True, name='Other', name_match=96.0, distance=None)))


if __name__ == '__main__':
    unittest.main()

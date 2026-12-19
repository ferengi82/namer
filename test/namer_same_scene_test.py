"""
One scene that ThePornDB knows under several sites, each entry with the exact phash of the file.
"""

import unittest
from typing import Optional

from namer.comparison_results import ComparisonResult, ComparisonResults, LookedUpFileInfo, SceneType


def entry(site: str, site_match: bool, name: str = 'A Scene', date: str = '2020-01-02', distance: Optional[int] = 0, kind: SceneType = SceneType.SCENE) -> ComparisonResult:
    looked_up = LookedUpFileInfo()
    looked_up.uuid = f'scenes/{site}-{name}-{date}'
    looked_up.site = site
    looked_up.name = name
    looked_up.date = date
    looked_up.type = kind
    return ComparisonResult(name=name, name_match=50.0, site_match=site_match, date_match=True, name_parts=None, looked_up=looked_up, phash_distance=distance, phash_duration=True)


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


if __name__ == '__main__':
    unittest.main()

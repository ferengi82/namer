"""
Several scenes match a movie: the only one with the runtime of the file is meant.
"""

import unittest
from typing import Optional
from unittest.mock import patch

from namer import metadataapi
from namer.comparison_results import ComparisonResult, ComparisonResults, HashType, LookedUpFileInfo, SceneHash, SceneType
from namer.fileinfo import FileInfo, parse_file_name
from namer.videophash import return_perceptual_hash
from test.utils import sample_config


def scene(name: str, duration: Optional[int], site: bool = True, date: bool = False, name_match: float = 50.0, distance: Optional[int] = 0) -> ComparisonResult:
    looked_up = LookedUpFileInfo()
    looked_up.uuid, looked_up.site, looked_up.name, looked_up.date, looked_up.type = f'scenes/{name}', 'Site', name, '2020-01-02', SceneType.SCENE
    looked_up.duration = duration
    return ComparisonResult(name=name, name_match=name_match, site_match=site, date_match=date, name_parts=None, looked_up=looked_up, phash_distance=distance, phash_duration=None if distance is None else True)


class RuntimeDecides(unittest.TestCase):
    def found(self, file_duration: Optional[int], *results: ComparisonResult, site: Optional[str] = 'Site') -> Optional[str]:
        info = FileInfo()
        info.site = site
        info.hashes = return_perceptual_hash(file_duration, '8001020304050607', 'a' * 16) if file_duration else None
        found = {match.looked_up.name if match else None for match in (ComparisonResults(order, info).get_match() for order in (list(results), list(reversed(results))))}
        self.assertEqual(len(found), 1, 'the order of the results must not matter')
        return found.pop()

    def test_the_only_fitting_runtime_decides(self):
        self.assertEqual(self.found(2065, scene('A', 2065), scene('B', 2043)), 'A')
        self.assertEqual(self.found(495, scene('A', 518), scene('B', 495), scene('C', 530)), 'B')

    def test_by_name_as_well(self):
        by_name = {'date': True, 'name_match': 95.0, 'distance': None}
        self.assertEqual(self.found(495, scene('A', 495, **by_name), scene('B', 518, **by_name)), 'A')

    def test_runtimes_are_rounded_differently(self):
        self.assertEqual(self.found(2065, scene('A', 2067), scene('B', 2068)), 'A')
        self.assertIsNone(self.found(2065, scene('A', 2068), scene('B', 2043)))

    def test_undecided_when_several_fit_or_none(self):
        self.assertIsNone(self.found(2065, scene('A', 2065), scene('B', 2066)))
        self.assertIsNone(self.found(2065, scene('A', 2065), scene('B', 2066), scene('C', 900)))
        self.assertIsNone(self.found(2065, scene('A', 1000), scene('B', 900)))

    def test_undecided_without_the_runtime_of_the_file(self):
        self.assertIsNone(self.found(None, scene('A', 2065), scene('B', 900)))
        self.assertIsNone(ComparisonResults([scene('A', 2065), scene('B', 900)], None).get_match())

    def test_scene_of_unknown_runtime(self):
        self.assertEqual(self.found(2065, scene('A', 2065), scene('B', None)), 'A')
        self.assertIsNone(self.found(2065, scene('A', None), scene('B', None)))

    def test_the_file_name_speaks_for_another_one(self):
        named = {'date': True, 'name_match': 100.0}
        self.assertIsNone(self.found(1189, scene('Other', 1189, site=False), scene('Blonde Fun', None, distance=None, **named)))
        self.assertIsNone(self.found(1748, scene('A', 1748, site=False, name_match=100.0), scene('B', 1773, distance=None, **named)))
        self.assertEqual(self.found(1748, scene('A', 1748, **named), scene('B', 1773, distance=None, **named)), 'A')

    def test_file_name_without_a_site(self):
        # then every site fits, and only date and title can speak for another scene
        fitting, other = scene('A', 2065, date=True, name_match=90.0), scene('B', None, date=True, name_match=95.0, distance=None)
        self.assertEqual(self.found(2065, fitting, other, site=None), 'A')
        self.assertIsNone(self.found(2065, scene('A', 2065, name_match=90.0), other, site=None))

    def test_a_scene_that_does_not_match_is_never_chosen(self):
        self.assertIsNone(self.found(2065, scene('A', 1000), scene('B', 900), scene('Similar', 2065, distance=4)))
        self.assertEqual(self.found(2065, scene('A', 2065), scene('B', 900), scene('Similar', 2065, distance=4)), 'A')

    def test_the_chosen_scene_is_looked_up(self):
        config = sample_config()
        phash = return_perceptual_hash(2065, '8001020304050607', 'a' * 16)
        info = parse_file_name('Some.Movie.mp4', config)
        info.hashes = phash
        scenes = []
        for name, duration in (('A', 2043), ('B', 2065)):
            found = scene(name, duration).looked_up
            found.hashes = [SceneHash('8001020304050607', HashType.PHASH, duration)]
            scenes.append(found)

        def answer(url, *_):
            return scenes if '?' in url else [found for found in scenes if url.endswith(f'/{found.name}')]

        with patch.object(metadataapi, '__get_metadataapi_net_info', side_effect=answer) as asked:
            self.assertEqual(metadataapi.match(info, config, phash).get_match().looked_up.name, 'B')
        self.assertEqual([call.args[0].rsplit('/', 1)[-1] for call in asked.call_args_list if '?' not in call.args[0]], ['B'])


if __name__ == '__main__':
    unittest.main()

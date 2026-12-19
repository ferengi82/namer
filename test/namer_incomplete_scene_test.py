"""
Scenes of ThePornDB with parts missing: one of them must not take the other results of a search with it.
"""

import copy
import unittest
from pathlib import Path
from unittest.mock import patch

import orjson

from namer import metadataapi
from test.utils import sample_config

SCENE = orjson.loads((Path(__file__).parent / 'ea.json').read_bytes())['data']
SCENE = SCENE[0] if isinstance(SCENE, list) else SCENE
to_data = getattr(metadataapi, '__metadataapi_response_to_data')  # noqa: B009


class IncompleteSceneTest(unittest.TestCase):
    def _read(self, *scenes):
        with patch.object(metadataapi, 'get_site_name', return_value='Asked'):
            return to_data({'data': list(scenes)}, 'url', '{}', None, sample_config())

    def test_missing_lists_are_empty(self):
        for key in ('performers', 'tags', 'hashes'):
            with self.subTest(key):
                scene = copy.deepcopy(SCENE)
                scene[key] = None
                found = self._read(scene)
                self.assertEqual(len(found), 1)
                self.assertEqual(getattr(found[0], key), [])

    def test_parent_and_network_without_details_are_asked_for(self):
        scene = copy.deepcopy(SCENE)
        scene['site'].update({'parent_id': 999991, 'parent': None, 'network_id': 999992, 'network': None})
        found = self._read(scene)
        self.assertEqual((found[0].parent, found[0].network), ('Asked', 'Asked'))

    def test_unusable_scene_is_left_out(self):
        for key, value in (('site', None), ('type', 'Clip'), ('type', None)):
            with self.subTest(key=key, value=value):
                broken = copy.deepcopy(SCENE)
                broken[key] = value
                found = self._read(broken, SCENE)
                self.assertEqual([info.name for info in found], [SCENE['title']])


if __name__ == '__main__':
    unittest.main()

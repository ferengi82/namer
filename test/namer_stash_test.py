"""
Finished movies are added to a Stash server, which is played here by FakeStash.
"""

import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from namer import stash
from namer.comparison_results import LookedUpFileInfo
from namer.configuration_utils import from_path_list, to_path_list
from namer.namer import main
from test.utils import environment, new_ea, sample_config

TPDB = 'https://theporndb.net/graphql'


class FakeStash:
    def __init__(self):
        self.jobs, self.scenes, self.found, self.updates, self.created, self.scans, self.searches = {}, [], [], [], [], [], []
        self.down = self.refuse_details = False
        self.taken, self.headers, self.error = {}, None, None

    def post(self, url, json, headers, timeout):  # noqa: A002
        if self.down:
            raise requests.ConnectionError('down')
        self.url, self.headers = url, headers
        try:
            data = {'data': self.answer(json['query'], json['variables'])}
        except stash.StashError as error:
            data = {'errors': [{'message': str(error)}]}
        return SimpleNamespace(ok=True, status_code=200, json=lambda: data)

    def answer(self, query, variables):
        if 'defaults' in query:
            return {'configuration': {'defaults': {'scan': {'scanGenerateCovers': True, 'scanGeneratePhashes': False, 'rescan': None}}}}
        if 'metadataScan' in query:
            self.scans.append(variables['input'])
            self.jobs[str(len(self.scans))] = 'READY'
            return {'metadataScan': str(len(self.scans))}
        if 'findJob' in query:
            status = self.jobs.get(variables['id'])
            return {'findJob': {'status': status} if status else None}
        if 'findScenes' in query:
            return {'findScenes': {'scenes': self.scenes}}
        if 'scrapeSingleScene' in query:
            if self.error:
                raise stash.StashError(self.error)
            self.searches.append(variables['input'])
            return {'scrapeSingleScene': self.found}
        if 'sceneUpdate' in query:
            self.updates.append(variables['input'])
            return {'sceneUpdate': {'id': '1'}}
        created = re.search(r'(\w+)Create\(', query)
        if created:
            values = variables['input']
            if values['name'] in self.taken or (self.refuse_details and 'birthdate' in values):
                raise stash.StashError('refused')
            self.created.append((created.group(1), values))
            return {created.group(0)[:-1]: {'id': f'new-{values["name"]}'}}
        kind = re.search(r'(find\w+)\(\w+_filter', query)
        return {kind.group(1): {kind.group(1)[4:].lower(): self.taken.get(variables['name'], [])}}


def scene_data(guid='guid-1', **more) -> dict:
    return {'title': 'A Title', 'code': '38769', 'date': '2012-06-12', 'urls': ['https://site/1'], 'image': 'data:image/png;base64,AA', 'remote_site_id': guid, 'studio': {'stored_id': '5', 'name': 'Site'}, 'performers': [{'stored_id': '7', 'name': 'Known'}], 'tags': [{'stored_id': '9', 'name': 'Tag'}], **more}


class StashTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.config = sample_config()
        self.config.database_path = self.dir / 'database'
        self.config.stash_enabled, self.config.stash_url, self.config.stash_api_key = True, 'http://stash:9999/', 'key'
        self.server = FakeStash()
        patcher = patch('namer.stash.requests.post', self.server.post)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.movie = self.dir / 'Site - 2012-06-12 - A Title.mp4'
        self.movie.write_bytes(b'movie')

    def add(self, uuid='scenes/1', guid='guid-1', movie=None):
        info = LookedUpFileInfo()
        info.uuid, info.guid = uuid, guid
        stash.add_to_stash(movie or self.movie, info, self.config)

    def pending(self):
        return [entry for entry in stash._read(self.config) if not entry.get('filled')]

    def in_stash(self, **more):
        self.server.scenes = [{'id': '0', 'files': [{'path': 'another'}], 'stash_ids': [], 'tags': [], 'performers': []}, {'id': '1', 'files': [{'path': str(self.movie)}], 'stash_ids': [], 'tags': [], 'performers': [], **more}]

    def follow_up(self, *jobs_done):
        for job in jobs_done:
            self.server.jobs.pop(job, None)
        stash.follow_up(self.config)

    def test_disabled(self):
        for enabled, url in ((False, 'http://stash:9999'), (True, '')):
            self.config.stash_enabled, self.config.stash_url = enabled, url
            self.add()
            self.assertEqual(self.pending(), [])

    def test_only_in_stash_dirs(self):
        self.config.stash_dirs = to_path_list(f'{self.dir / "0-studio"}, {self.dir / "0-studio_av1"},')
        for name, added in (('0-studio/Site', True), ('0-studio_av1', True), ('0-studio_other', False), ('0-vr_studio/Site', False), ('.', False)):
            with self.subTest(name):
                stash._change(self.config, lambda _: [])
                movie = self.dir / name / 'movie.mp4'
                movie.parent.mkdir(parents=True, exist_ok=True)
                movie.write_bytes(b'movie')
                self.add(movie=movie)
                self.assertEqual(len(self.pending()), int(added))
        self.assertEqual(to_path_list(from_path_list(self.config.stash_dirs)), self.config.stash_dirs)
        self.assertEqual((to_path_list(''), to_path_list(None)), ([], []))

    def test_renamed_by_another_program(self):
        self.add()
        self.follow_up()
        (self.dir / 'another.mp4').write_bytes(b'other movie')
        self.movie = self.movie.rename(self.dir / '[a] Site - 2012-06-12 - A Title [site-1].mp4')
        self.follow_up()
        self.assertEqual([scan['paths'] for scan in self.server.scans][1:], [[str(self.movie)]])
        self.in_stash()
        self.server.found = [scene_data()]
        self.follow_up('1', '2')
        self.assertEqual((self.server.searches, len(self.server.updates), self.pending()), ([{'query': 'guid-1'}], 1, []))

    def test_renamed_after_it_was_added(self):
        self.server.found = [scene_data()]
        self.in_stash()
        self.add()
        self.follow_up()
        self.follow_up('1')
        self.follow_up()  # nothing to do while it keeps its name
        self.assertEqual((len(self.server.updates), len(self.server.scans)), (1, 1))

        self.movie = self.movie.rename(self.dir / 'renamed.mp4')
        self.follow_up()
        self.assertEqual(self.server.scans[1]['paths'], [str(self.movie)])
        self.in_stash(stash_ids=[{'endpoint': TPDB, 'stash_id': 'guid-1'}])
        self.follow_up('2')
        self.assertEqual((len(self.server.updates), len(self.server.scans), self.pending()), (1, 2, []))

        stash._change(self.config, lambda entries: [{**entry, 'filled': 1} for entry in entries])
        self.follow_up()
        self.assertEqual(stash._read(self.config), [])

    def test_renamed_is_not_guessed(self):
        self.add()
        stat = self.movie.stat()
        for name in ('one.mp4', 'two.mp4'):
            (self.dir / name).write_bytes(b'movie')
            os.utime(self.dir / name, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.movie.unlink()
        self.follow_up()
        self.assertEqual((self.pending(), self.server.scans), ([], []))

    def test_scene_is_filled_by_id_once_scanned(self):
        self.add()
        self.follow_up()
        self.assertEqual(self.server.scans, [{'paths': [str(self.movie)], 'scanGenerateCovers': True, 'scanGeneratePhashes': True}])
        self.assertEqual((self.server.url, self.server.headers), ('http://stash:9999/graphql', {'ApiKey': 'key'}))

        # an older entry of the path is there already, but the scan still waits
        self.in_stash()
        self.follow_up()
        self.assertEqual((self.server.updates, len(self.server.scans)), ([], 1))

        self.server.found = [scene_data('other'), scene_data()]
        self.follow_up('1')
        self.assertEqual(self.server.searches, [{'query': 'guid-1'}])
        update = self.server.updates[0]
        self.assertEqual((update['id'], update['title'], update['studio_id'], update['performer_ids'], update['tag_ids']), ('1', 'A Title', '5', ['7'], ['9']))
        self.assertEqual(update['stash_ids'], [{'endpoint': TPDB, 'stash_id': 'guid-1'}])
        self.assertEqual(update['cover_image'], 'data:image/png;base64,AA')
        self.assertNotIn('details', update)
        self.assertEqual(self.pending(), [])

    def test_without_id_by_fingerprint_if_only_one(self):
        for uuid, found, updates in (('movies/1', [scene_data()], 1), ('movies/1', [scene_data(), scene_data('2')], 0)):
            with self.subTest(len(found)):
                self.server.updates, self.server.searches, self.server.found = [], [], found
                self.in_stash()
                self.add(uuid=uuid)
                self.follow_up()
                self.follow_up(str(len(self.server.scans)))
                self.assertEqual(self.server.searches, [{'scene_id': '1'}])
                self.assertEqual((len(self.server.updates), self.pending()), (updates, []))

    def test_what_is_there_is_kept_except_of_another_scene(self):
        other_box = {'endpoint': 'https://stashdb.org/graphql', 'stash_id': 'x'}
        for known, performers in (([], ['3', '7']), ([{'endpoint': TPDB, 'stash_id': 'wrong'}], ['7'])):
            with self.subTest(known):
                self.server.updates = []
                self.server.found = [scene_data()]
                self.in_stash(stash_ids=[other_box] + known, performers=[{'id': '3'}])
                self.add()
                self.follow_up()
                self.follow_up(str(len(self.server.scans)))
                self.assertEqual(self.server.updates[0]['performer_ids'], performers)
                self.assertEqual(self.server.updates[0]['stash_ids'], [other_box, {'endpoint': TPDB, 'stash_id': 'guid-1'}])

    def test_scene_with_its_id_is_left_alone(self):
        self.in_stash(stash_ids=[{'endpoint': TPDB, 'stash_id': 'guid-1'}])
        self.add()
        self.follow_up()
        self.follow_up('1')
        self.assertEqual((self.server.updates, self.pending()), ([], []))

    def test_missing_entries_are_created(self):
        self.server.taken = {'Taken': [{'id': '44', 'stash_ids': []}], 'Namesake': [{'id': '45', 'stash_ids': [{'endpoint': TPDB}]}]}
        performers = [{'name': 'New', 'remote_site_id': 'p1', 'height': '175', 'weight': 'x', 'aliases': 'B, New, A', 'images': ['img']}, {'name': 'Taken', 'remote_site_id': 'p2'}, {'name': 'Namesake', 'remote_site_id': 'p3'}]
        self.server.found = [scene_data(performers=performers, tags=[{'name': 'Fresh'}], studio={'name': 'Child', 'remote_site_id': 's1', 'parent': {'name': 'Parent'}})]
        self.in_stash()
        self.add()
        self.follow_up()
        self.follow_up('1')
        update = self.server.updates[0]
        self.assertEqual((update['performer_ids'], update['tag_ids'], update['studio_id']), (['new-New', '44'], ['new-Fresh'], 'new-Child'))
        created = {values['name']: values for _, values in self.server.created}
        self.assertEqual(created['New'], {'name': 'New', 'stash_ids': [{'endpoint': TPDB, 'stash_id': 'p1'}], 'height_cm': 175, 'alias_list': ['A', 'B'], 'image': 'img'})
        self.assertEqual(created['Child']['parent_id'], 'new-Parent')

    def test_performer_without_the_refused_details(self):
        self.server.refuse_details = True
        self.server.found = [scene_data(performers=[{'name': 'New', 'birthdate': 'odd', 'remote_site_id': 'p1'}])]
        self.in_stash()
        self.add()
        self.follow_up()
        self.follow_up('1')
        self.assertEqual(self.server.updates[0]['performer_ids'], ['new-New'])

    def test_not_in_a_library(self):
        self.add()
        for scan in range(stash.MAX_SCANS):
            self.follow_up(str(scan))
            self.assertEqual(len(self.pending()), 1)
        self.follow_up(str(stash.MAX_SCANS))
        self.assertEqual((len(self.server.scans), self.pending()), (stash.MAX_SCANS, []))

    def test_errors_are_tried_again(self):
        self.add()
        self.server.down = True
        with self.assertRaises(requests.ConnectionError):
            self.follow_up()
        self.server.down = False
        self.follow_up()
        self.in_stash()
        self.server.error = 'ThePornDB is down'
        self.follow_up('1')
        entry = self.pending()[0]
        self.assertEqual(entry['tries'], 1)
        self.assertGreater(entry['next'], time.time() + 30)

        self.follow_up()  # not before its time
        self.assertEqual(self.pending()[0]['tries'], 1)
        stash._change(self.config, lambda entries: [{**entries[0], 'next': 0, 'tries': stash.MAX_TRIES - 1}])
        self.follow_up()
        self.assertEqual(self.pending(), [])

    def test_gone_unreadable_and_same_path(self):
        self.add(guid='old')
        self.add(guid='new')
        self.assertEqual([entry['guid'] for entry in self.pending()], ['new'])
        self.movie.unlink()
        self.follow_up()
        self.assertEqual((self.pending(), self.server.scans), ([], []))
        for text in ('no json', '{}', '[1, {}]'):
            stash._file(self.config).write_text(text)
            self.assertEqual(self.pending(), [])

    def test_finished_anew_meanwhile(self):
        self.add(guid='old')
        old = self.pending()[0]
        time.sleep(0.01)
        self.add(guid='new')
        stash._save(self.config, old, done=True)
        self.assertEqual([entry['guid'] for entry in self.pending()], ['new'])

    def test_noted_when_a_movie_is_finished(self):
        with environment() as (temp_dir, _fake_tpdb, config):
            movie = new_ea(temp_dir, use_dir=False)
            with patch('namer.namer.add_to_stash') as noted:
                main(['-f', str(movie.file), '-c', str(config.config_file)])
        video, metadata, _ = noted.call_args.args
        self.assertEqual(video.suffix, '.mp4')
        self.assertTrue(metadata.guid)
        self.assertTrue(metadata.uuid.startswith('scenes/'))

    def test_key_is_not_logged(self):
        self.config.stash_api_key = 'very-secret'
        self.assertNotIn('very-secret', str(self.config))
        self.assertNotIn('very-secret', json.dumps(self.config.to_dict(), default=str))


if __name__ == '__main__':
    unittest.main()

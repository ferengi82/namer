"""
The same movie downloaded again, under another name: its phash is known, taking it again took minutes for 8k movies.
"""

import os
import tempfile
import unittest
from pathlib import Path
from typing import Optional
from unittest import mock

from namer import namer as namer_module
from namer.command import make_command
from namer.comparison_results import ComparisonResults, LookedUpFileInfo
from namer.database import write_file_to_database
from namer.ffmpeg import _parse_ffprobe_output
from namer.models import db
from namer.namer import process_file
from namer.videophash import return_perceptual_hash
from test.utils import sample_config

KNOWN = '88982eebd3552d9c'
OTHER = 'c83219e2fcc39c7a'


class Movies(unittest.TestCase):
    def setUp(self):
        # pylint: disable=consider-using-with
        tmpdir = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(tmpdir.cleanup)
        self.dir = Path(tmpdir.name).resolve()
        if db.provider is None:
            db.bind(provider='sqlite', filename=':memory:')
            db.generate_mapping(create_tables=True)
        self.config = sample_config()
        self.config.min_file_size = 0
        self.config.use_database = self.config.search_phash = self.config.use_alt_phash_tool = True
        self.config.send_phash = False
        self.config.write_namer_failed_log = False
        self.config.failed_dir = self.dir / 'failed'
        self.config.failed_dir.mkdir()
        self.content = os.urandom(200_000)

    def _movie(self, name: str, content: bytes) -> Path:
        movie = self.dir / name
        movie.write_bytes(content)
        return movie

    def _store(self, *phashes: str):
        movie = self._movie('earlier.mp4', self.content)
        for phash in phashes:
            write_file_to_database(movie, return_perceptual_hash(60, phash, self.config.vph_alt.get_oshash(movie)))
        movie.unlink()


class KnownPhashTest(Movies):
    def _process(self, movie: Path, taken: str = OTHER, matching: str = ''):
        """Returns the phashes ThePornDB was asked for, and how often the screenshots were taken"""
        asked = []

        def match(_parts, _config, phash=None):
            asked.append(str(phash.phash))
            found = ComparisonResults([], None)
            found.get_match = lambda: mock.Mock(looked_up=None) if asked[-1] == matching else None
            return found

        with mock.patch.object(namer_module, 'match', match), mock.patch.object(self.config.vph_alt, 'get_hashes', return_value=return_perceptual_hash(60, taken, '0' * 16)) as get_hashes:
            process_file(make_command(movie, self.config))
        return asked, get_hashes.call_count

    def test_known_phash_is_enough_when_it_matches(self):
        self._store(KNOWN)
        self.assertEqual(self._process(self._movie('again.mp4', self.content), matching=KNOWN), ([KNOWN], 0))

    def test_without_a_match_it_is_taken_again(self):
        self._store(KNOWN)
        self.assertEqual(self._process(self._movie('again.mp4', self.content)), ([KNOWN, OTHER], 1))

    def test_the_same_phash_is_not_searched_twice(self):
        self._store(KNOWN)
        self.assertEqual(self._process(self._movie('again.mp4', self.content), taken=KNOWN), ([KNOWN], 1))

    def test_other_movies_and_contradicting_phashes(self):
        self._store(KNOWN)
        self.assertEqual(self._process(self._movie('other.mp4', os.urandom(200_000))), ([OTHER], 1))
        self._store(OTHER)
        self.assertEqual(self._process(self._movie('again.mp4', self.content)), ([OTHER], 1))

    def test_without_database(self):
        self._store(KNOWN)
        self.config.use_database = False
        self.assertEqual(self._process(self._movie('again.mp4', self.content)), ([OTHER], 1))


class FinishedMovieTest(Movies):
    """The tags change size and content of a movie, its pictures stay: the phash is kept for the finished file"""

    def setUp(self):
        super().setUp()
        self.config.preserve_duplicates = False
        self.config.dest_dir = self.dir / 'dest'
        self.config.dest_dir.mkdir()
        self.config.new_relative_path_name = '{site} - {date} - {name}.{ext}'

    def _finish(self, content: bytes, taken: str = KNOWN, tpdb_id: Optional[str] = None):
        """A movie is named and tagged. Returns how often the screenshots were taken, and the files there are"""
        scene = LookedUpFileInfo()
        scene.site, scene.date, scene.name, scene.performers = 'Site', '2022-01-03', 'Title', []
        command = make_command(self._movie('Site.22.01.03.Title.mp4', content), self.config)
        command.tpdb_id = tpdb_id
        scene.original_parsed_filename = command.parsed_file
        found = ComparisonResults([], None)
        found.get_match = lambda: mock.Mock(looked_up=scene)

        def tag(video, *_):
            video.write_bytes(video.read_bytes() + b'tags')

        probe = _parse_ffprobe_output({'streams': [{'index': 0, 'codec_type': 'video', 'codec_name': 'h264', 'height': 1080, 'disposition': {'default': 1, 'attached_pic': 0}}], 'format': {'duration': '60'}})
        with (
            mock.patch.object(namer_module, 'match', return_value=found),
            mock.patch.object(namer_module, 'get_complete_metadataapi_net_fileinfo', return_value=scene),
            mock.patch.object(namer_module, 'tag_in_place', tag),
            mock.patch.object(type(self.config.ffmpeg), 'ffprobe', return_value=probe),
            mock.patch.object(self.config.vph_alt, 'get_hashes', side_effect=lambda file, **_: return_perceptual_hash(60, taken, self.config.vph_alt.get_oshash(file))) as get_hashes,
        ):
            process_file(command)
        return get_hashes.call_count, len(list(self.config.dest_dir.iterdir()))

    def test_second_download(self):
        self.assertEqual(self._finish(self.content), (1, 1))
        self.assertEqual(self._finish(self.content), (0, 1))

    def test_other_movie_of_the_same_name(self):
        self.assertEqual(self._finish(self.content), (1, 1))
        self.assertEqual(self._finish(os.urandom(200_000), taken=OTHER), (1, 2))

    def test_assigned_by_hand(self):
        self.assertEqual(self._finish(self.content), (1, 1))
        self.content = os.urandom(200_000)
        self._store(OTHER)
        self.assertEqual(self._finish(self.content, tpdb_id='scenes/1'), (0, 2))

    def test_a_locked_database_does_not_stop_a_finished_movie(self):
        with mock.patch.object(namer_module, 'write_file_to_database', side_effect=[None, OSError('database is locked')]):
            self.assertEqual(self._finish(self.content), (1, 1))


if __name__ == '__main__':
    unittest.main()

"""
The same movie downloaded again, under another name: its phash is known, taking it again took minutes for 8k movies.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from namer import namer as namer_module
from namer.command import make_command
from namer.comparison_results import ComparisonResults
from namer.database import write_file_to_database
from namer.models import db
from namer.namer import process_file
from namer.videophash import return_perceptual_hash
from test.utils import sample_config

KNOWN = '88982eebd3552d9c'
OTHER = 'c83219e2fcc39c7a'


class KnownPhashTest(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()

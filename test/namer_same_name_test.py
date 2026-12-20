"""
Different scenes may share site, date and title (the parts of a movie at ThePornDB): with preserve_duplicates off only
copies of one scene may be deleted.
"""

import tempfile
import unittest
from itertools import permutations
from pathlib import Path
from typing import Dict, Optional
from unittest.mock import patch

from namer.command import make_command, move_to_final_location
from namer.comparison_results import LookedUpFileInfo
from namer.ffmpeg import _parse_ffprobe_output
from namer.videophash import return_perceptual_hash
from test.utils import sample_config


def _probe(file: Path):
    """the files of this test hold their runtime and height"""
    duration, height = file.read_text().split()[:2]
    if duration == 'damaged':
        return None
    stream = {'index': 0, 'codec_type': 'video', 'codec_name': 'h264', 'height': int(height), 'disposition': {'default': 1, 'attached_pic': 0}}
    return _parse_ffprobe_output({'streams': [stream], 'format': {'duration': duration}})


class SameNameTest(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.dir = Path(temp_dir.name).resolve()
        self.config = sample_config()
        self.config.min_file_size = 0
        self.config.preserve_duplicates = False
        self.config.max_desired_resolutions = -1
        self.config.new_relative_path_name = '{site}/{site} - {date} - {name}.{ext}'
        patcher = patch.object(type(self.config.ffmpeg), 'ffprobe', side_effect=_probe)
        self.ffprobe = patcher.start()
        self.addCleanup(patcher.stop)

    def arrive(self, root: Path, *movies: str, phashes: Optional[Dict[str, Optional[str]]] = None):
        self.config.work_dir, self.config.dest_dir = root / 'work', root / 'dest'
        self.config.work_dir.mkdir(parents=True, exist_ok=True)
        self.config.dest_dir.mkdir(exist_ok=True)
        results = []
        for movie in movies:
            file = self.config.work_dir / 'Site.22.01.03.Title.mp4'
            file.write_text(movie)
            command = make_command(file, self.config)
            command.parsed_file.hashes = phashes and self.phash(phashes, file)
            metadata = LookedUpFileInfo()
            metadata.site, metadata.date, metadata.name, metadata.performers = 'Site', '2022-01-03', 'Title', []
            metadata.original_parsed_filename = command.parsed_file
            result = move_to_final_location(command, metadata)
            self.assertTrue(result.target_movie_file.is_file())
            results.append((result.target_movie_file.name, result.target_movie_file.read_text(), result.kept_existing))
        return results, sorted(file.read_text() for file in (root / 'dest').rglob('*.mp4'))

    @staticmethod
    def phash(phashes: Dict[str, Optional[str]], file: Path):
        found = phashes[file.read_text()]
        return return_perceptual_hash(1347, found, 'a' * 16) if found else None

    def test_other_pictures_are_no_copy(self):
        # two parts of one movie with the same runtime: one was deleted as a copy of the other
        for number, (second, kept) in enumerate({'fedcba9876543210': 2, '0123456789abcdee': 1, None: 1}.items()):
            phashes = {'1347 1080': '0123456789abcdef', '1348 1080': second}
            with self.subTest(second), patch('namer.namer.calculate_phash', side_effect=lambda file, _config, known=phashes: self.phash(known, file)) as calculated:
                _, left = self.arrive(self.dir / f'pictures{number}', *phashes, phashes=phashes)
                self.assertEqual(len(left), kept)
                self.assertLessEqual(calculated.call_count, 1)

    def test_pictures_are_compared_only_before_deleting(self):
        phashes = {'1347 1080': '0123456789abcdef', '1533 1080': 'fedcba9876543210'}
        with patch('namer.namer.calculate_phash') as calculated:
            self.arrive(self.dir / 'runtime', *phashes, phashes=phashes)
            calculated.assert_not_called()

    def test_scenes_of_other_runtime_are_all_kept(self):
        scenes = ('1347 1080', '1381 1080', '1533 1080')
        for number, order in enumerate(permutations(scenes)):
            with self.subTest(order=order):
                results, left = self.arrive(self.dir / str(number), *order)
                self.assertEqual(left, sorted(scenes))
                self.assertEqual([text for _, text, _ in results], list(order))
                self.assertFalse(any(kept for _, _, kept in results))

    def test_better_copy_replaces_the_one_of_its_scene(self):
        results, left = self.arrive(self.dir, '1347 1080', '1533 720', '1533.5 1080')
        self.assertEqual(left, ['1347 1080', '1533.5 1080'])
        self.assertEqual(results[2], (results[1][0], '1533.5 1080', False))

    def test_worse_copy_is_deleted(self):
        results, left = self.arrive(self.dir, '1347 1080', '1533 1080', '1533 720')
        self.assertEqual(left, ['1347 1080', '1533 1080'])
        self.assertEqual(results[2], (results[1][0], '1533 1080', True))

    def test_unreadable_ones_are_not_compared(self):
        _, left = self.arrive(self.dir, 'damaged 1', 'damaged 2', '1533 1080')
        self.assertEqual(left, ['1533 1080', 'damaged 1', 'damaged 2'])

    def test_nothing_to_compare_without_another_one(self):
        self.arrive(self.dir, '1347 1080')
        self.ffprobe.assert_not_called()


if __name__ == '__main__':
    unittest.main()

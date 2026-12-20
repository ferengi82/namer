"""
Rights and owner are set for what namer creates and moves, and for nothing else.
"""

import tempfile
import unittest
from pathlib import Path
from platform import system

from namer.command import make_command, move_to_final_location
from namer.comparison_results import LookedUpFileInfo, SceneType
from test.utils import sample_config


@unittest.skipIf(system() == 'Windows', 'no such rights')
class PermissionsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = sample_config()
        self.config.min_file_size = 0
        self.config.dest_dir, self.config.work_dir = self.root / 'archive', self.root / 'work'
        self.config.new_relative_path_name = self.config.new_relative_path_name_scene = '0-studio/{site}/{site} - {date} - {name}.{ext}'
        self.config.update_permissions_ownership = True
        self.config.set_dir_permissions, self.config.set_file_permissions = 777, 666
        self.config.del_other_files = False
        for folder in (self.config.dest_dir, self.config.work_dir):
            folder.mkdir()
            folder.chmod(0o750)

    def rights(self, path: str) -> str:
        return oct((self.config.dest_dir / path).stat().st_mode & 0o777)

    def move(self, movie: str):
        source = self.config.work_dir / movie
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(b'movie')
        (source.parent / 'extras').mkdir(exist_ok=True)
        (source.parent / 'extras' / 'cover.jpg').write_bytes(b'picture')
        for path in (source, source.parent / 'extras' / 'cover.jpg'):
            path.chmod(0o640)
        (source.parent / 'extras').chmod(0o750)
        scene = LookedUpFileInfo()
        scene.site, scene.date, scene.name, scene.type = 'Site', '2022-01-01', 'Title', SceneType.SCENE
        command = make_command(self.config.work_dir / Path(movie).parts[0], self.config)
        scene.original_parsed_filename = command.parsed_file
        return move_to_final_location(command, scene)

    def test_a_new_studio_folder_gets_them_for_a_single_file(self):
        """
        Only the movie got them, 244 folders of a real archive belonged to root and nobody else could write there.
        """
        self.move('movie.mp4')
        self.assertEqual(self.rights('0-studio/Site/Site - 2022-01-01 - Title.mp4'), '0o666')
        self.assertEqual(self.rights('0-studio/Site'), '0o777')
        self.assertEqual(self.rights('0-studio'), '0o777')
        self.assertEqual(self.rights('.'), '0o750')

    def test_the_other_movies_of_the_studio_keep_theirs(self):
        studio = self.config.dest_dir / '0-studio' / 'Site'
        (studio / 'private').mkdir(parents=True)
        for path in (studio / 'other.mp4', studio / 'private' / 'another.mp4'):
            path.write_bytes(b'x')
            path.chmod(0o600)
        (studio / 'private').chmod(0o700)
        self.move('folder/movie.mp4')
        for path, rights in {
            'Site - 2022-01-01 - Title.mp4': '0o666',
            'extras': '0o777',
            'extras/cover.jpg': '0o666',
            '.': '0o777',
            'other.mp4': '0o600',
            'private': '0o700',
            'private/another.mp4': '0o600',
        }.items():
            with self.subTest(path):
                self.assertEqual(self.rights(f'0-studio/Site/{path}'), rights)
        self.assertEqual(self.rights('.'), '0o750')


if __name__ == '__main__':
    unittest.main()

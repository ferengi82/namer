"""
What namer shows: the hash command, the performers in file names and the templates of the web interface.
"""

import contextlib
import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from jinja2 import Environment, FileSystemLoader
from loguru import logger

from namer import videohashes
from namer.comparison_results import LookedUpFileInfo, Performer
from test import utils
from test.utils import sample_config

TEMPLATES = Path(__file__).resolve().parent.parent / 'src' / 'templates'


class OutputTest(unittest.TestCase):
    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def test_hash_of_an_unreadable_movie(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir, mock.patch.object(videohashes, 'default_config', return_value=sample_config()):
            movie = Path(tmpdir) / 'broken.mp4'
            movie.write_bytes(b'no movie')
            with self.assertRaises(SystemExit) as stopped, contextlib.redirect_stdout(output):
                videohashes.main(['-f', str(movie)])
        self.assertIn('broken.mp4', str(stopped.exception.code))
        self.assertEqual(output.getvalue(), '')  # scripts read the hashes from there

    def test_performer_sites_are_the_names_on_the_site(self):
        info = LookedUpFileInfo()
        info.performers = [Performer('Jane Doe', 'Female'), Performer('John Doe', 'Male'), Performer('Nobody', 'Male')]
        info.performers[0].alias = 'Jane'
        info.performers[1].alias = 'John'
        values = info.as_dict(sample_config())
        self.assertEqual(values['performer-sites'], 'Jane')
        self.assertEqual(values['all_performer-sites'], 'Jane, John')

    def test_performer_badges(self):
        environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True)
        template = environment.get_template('components/performersBadges.html')
        for role, icon in (('Transgender Male', 'gender-trans'), ('Transgender Female', 'gender-trans'), ('Male', 'gender-male')):
            with self.subTest(role):
                html = template.render(file={'looked_up': {'performers': [{'name': 'Some One', 'role': role, 'disambiguation': None}]}})
                self.assertIn(f'bi-{icon}"', html)

    def test_no_log_no_completed_date(self):
        environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True)
        environment.filters['timestamp_to_datetime'] = datetime.fromtimestamp
        environment.filters['strftime'] = lambda value, pattern: value.strftime(pattern)
        config = sample_config()
        config.add_complete_column = True
        config.add_columns_from_log = False
        now = 1_790_000_000
        for log_time, dates in ((0, 1), (now, 2)):
            with self.subTest(log_time=log_time):
                movie = {'file': 'movie.mp4', 'name': 'movie', 'ext': 'MP4', 'update_time': now, 'size': 1, 'log_time': log_time}
                html = environment.get_template('render/failedFiles.html').render(data=[movie], config=config, active_page='failed')
                self.assertNotIn('1970', html)
                self.assertEqual(html.count(datetime.fromtimestamp(now).strftime('%d-%m-%Y')), dates)


if __name__ == '__main__':
    unittest.main()

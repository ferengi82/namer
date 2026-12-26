"""
Tests of the review page: order of the scenes, pages, pictures, routes, and the page in a browser.
"""

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import patch

import ffmpeg
from flask import Flask
from PIL import Image
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.wait import WebDriverWait

from namer.command import write_log_file
from namer.comparison_results import ComparisonResult, ComparisonResults, LookedUpFileInfo, Performer, SceneType
from namer.fileinfo import FileInfo
from namer.web import review as review_module
from namer.web import stills as stills_module
from namer.web.review import FailedList, candidates, names_performer, names_studio, review_page
from namer.web.server import NamerWebServer
from namer.web.stills import MISSING, READY, WAITING, Stills
from test.utils import Wait, sample_config
from test.web.namer_web_test import default_os_browser


def scene(number, name_match=0.0, distance=None, duration=None, name=None):
    looked_up = LookedUpFileInfo()
    looked_up.uuid = f'scenes/{number}'
    looked_up.type = SceneType.SCENE
    looked_up.name = name or f'Scene {number}'
    looked_up.site = 'Site'
    looked_up.date = '2020-01-02'
    looked_up.duration = duration
    looked_up.original_query = looked_up.original_response = ''
    looked_up.performers = [Performer('Jane Doe', 'Female')]
    return ComparisonResult(name=looked_up.name, name_match=name_match, date_match=False, site_match=False, name_parts=None, looked_up=looked_up, phash_distance=distance, phash_duration=None)


def ids(found):
    return [candidate['scene_id'].rpartition('/')[2] for candidate in found]


class CandidatesTest(unittest.TestCase):
    def test_phash_before_runtime_before_name(self):
        found = candidates([scene(1, 99), scene(2, 10, duration=602), scene(3, 5, distance=8), scene(4, 1, distance=0), scene(5, 100, distance=9)], 600)
        self.assertEqual(ids(found), ['4', '3', '2', '5', '1'])
        self.assertEqual([candidate['suggestion'] for candidate in found], [True, False, False, False, False])

    def test_ties_go_to_the_next_rule(self):
        found = candidates([scene(1, 50, distance=0, duration=900), scene(2, 10, distance=0, duration=601), scene(3, 20, distance=0, duration=599)], 600)
        self.assertEqual(ids(found), ['3', '2', '1'])

    def test_a_name_alone_is_no_suggestion(self):
        self.assertFalse(candidates([scene(1, 100, duration=603)], 600)[0]['suggestion'])
        self.assertFalse(candidates([scene(1, 100, duration=600)], None)[0]['suggestion'])

    def test_each_scene_once_with_its_best_result(self):
        found = candidates([scene(1, 50), scene(2, 40), scene(1, 50, distance=2)], None)
        self.assertEqual(ids(found), ['1', '2'])
        self.assertEqual(found[0]['phash_distance'], 2)

    def test_results_of_a_search(self):
        found = candidates([{'name_match': 3.0, 'phash_distance': None, 'looked_up': {'uuid': 'scenes/7', 'type': 'Scene', 'name': 'x', 'duration': 60, 'performers': None}}], 61)
        self.assertEqual((ids(found), found[0]['difference'], found[0]['suggestion']), (['7'], -1, True))

    def test_pictures_of_three_performers_women_first(self):
        result = scene(1)
        result.looked_up.performers = [Performer('Him', 'Male', 'him.jpg'), Performer('No Picture', 'Female'), Performer('A', 'Female', 'a.jpg'), Performer('B', None, 'b.jpg'), Performer('C', 'Female', 'c.jpg')]
        found = candidates([result], None)[0]
        self.assertEqual([picture['name'] for picture in found['performer_pictures']], ['A', 'C', 'Him'])
        self.assertEqual(len(found['performers']), 5)
        self.assertEqual(candidates([scene(2)], None)[0]['performer_pictures'], [])

    def test_performers_of_the_file_name(self):
        for file, names in (
            ("Studio - 2013-07-31 - My Gang Bang #05 Kiki D'Aire.mp4", ["Kiki D'Aire"]),
            ('DigitalPlayground.com.Ella.Hughes/scandalous-scene-1.mp4', ['Ella Hughes']),
            ('ellahughes_01.mp4', ['Ella Hughes']),
            ('Teaching Judy.mp4', ['Judy 40508']),
            ('Studio - Zoe Doll.mp4', ['Zoë Doll (US)']),
            ('Studio - Old Name.mp4', ['New Name', 'Old Name']),
        ):
            self.assertTrue(names_performer(file, *names), (file, names))
        for file, names in (('Joanna Anna.mp4', ['Ann']), ('Ella Smith and Kate Hughes.mp4', ['Ella Hughes']), ('Movie 40508.mp4', ['Judy 40508']), ('a b.mp4', ['A', None, '', '🙂'])):
            self.assertFalse(names_performer(file, *names), (file, names))

    def test_a_first_name_is_not_the_performer_with_the_whole_name(self):
        first, second = scene(1), scene(2)
        first.looked_up.performers = [Performer('Alexa Tomas', 'Female')]
        second.looked_up.performers = [Performer('Alexa', 'Female'), Performer('Giselle', 'Female', alias='Alexa'), Performer('Kate', 'Female')]

        def named(file, *results):
            return [performer['name'] for candidate in candidates(results, None, file) for performer in candidate['performers'] if performer['in_file_name']]

        self.assertEqual(named('Alexa.Tomas.and.Kate.mp4', first, second), ['Alexa Tomas', 'Kate'])
        self.assertEqual(named('Alexa.mp4', first, second), ['Alexa', 'Giselle'])

    def test_performers_of_the_file_name_come_first(self):
        result = scene(1)
        result.looked_up.performers = [Performer(name, 'Female', f'{name}.jpg') for name in ('Amy Aa', 'Bea Bb', 'Cat Cc')] + [Performer('Dan Dd', 'Male', 'dan.jpg')]
        found = candidates([result], None, 'Studio - Title Dan Dd.mp4')[0]
        self.assertEqual([(picture['name'], picture['in_file_name']) for picture in found['performer_pictures']], [('Dan Dd', True), ('Amy Aa', False), ('Bea Bb', False)])
        self.assertEqual([performer['name'] for performer in found['performers']], ['Amy Aa', 'Bea Bb', 'Cat Cc', 'Dan Dd'])

    def test_studio_of_the_file_name(self):
        for file, studio in (
            ("[a] Devil's Film - 2006-08-18 - Title.mp4", 'Devils Film'),
            ('DigitalPlayground.com.Ella.Hughes/scandalous-scene-1.mp4', 'Digital Playground'),
            ('evilangel.21.02.03.title.mp4', 'Evil Angel'),
            ('Ass Factory - Title.mp4', 'The Ass Factory'),
            ('Alex Blake - ManyVids - Title.mp4', 'Manyvids'),
        ):
            self.assertTrue(names_studio(file, studio), file)
        for file, studio in (('Alex Blake - Title.mp4', 'Alex D'), ('Digital Playground - Title.mp4', 'Digital Playground Episodes'), ('Title of Evil Angel.mp4', 'Evil Angel'), ('a.mp4', None), ('a.mp4', '')):
            self.assertFalse(names_studio(file, studio), file)
        self.assertTrue(names_studio('ea.21.02.03.title.mp4', 'Evil Angel', 'EvilAngel'))
        self.assertFalse(names_studio('Alex.mp4', 'Alex D', 'Alex'))
        self.assertEqual([found['same_studio'] for found in candidates([scene(1)], None, 'Site - Title.mp4')], [True])

    def test_nothing(self):
        self.assertEqual(candidates(None, 5), [])


class ReviewCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='namer_review_test_'))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.config = sample_config()
        for name in ('failed', 'work', 'database'):
            (self.dir / name).mkdir()
        self.config.failed_dir, self.config.work_dir, self.config.database_path = self.dir / 'failed', self.dir / 'work', self.dir / 'database'
        self.config.write_namer_failed_log = self.config.add_columns_from_log = self.config.allow_delete_files = True
        self.config.min_file_size = 0
        self.config.review_stills = 3

    def movie(self, name, results=None, data=b'12345'):
        file = self.config.failed_dir / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        if results is not None:
            write_log_file(file, ComparisonResults(results, FileInfo()), self.config)
        return file


@patch('namer.web.actions.movie_duration', return_value=600)
class ReviewPageTest(ReviewCase):
    def names(self, **options):
        return [movie['file'] for movie in review_page(self.config, FailedList(self.config), **options).movies]

    def test_sorting_and_search(self, _):
        self.movie('b.mp4', [scene(1, 90)])
        self.movie('a.mp4', [scene(1, 20)])
        os.utime(self.movie('dir/C one.mp4'), (1, 1))
        self.assertEqual(self.names(), ['b.mp4', 'a.mp4', str(Path('dir/C one.mp4'))])
        self.assertEqual(self.names(sort='name'), ['a.mp4', 'b.mp4', str(Path('dir/C one.mp4'))])
        self.assertEqual(self.names(sort='date')[-1], str(Path('dir/C one.mp4')))
        self.assertEqual(self.names(query='ONE c'), [str(Path('dir/C one.mp4'))])

    def test_pages(self, _):
        for number in range(23):
            self.movie(f'{number:02}.mp4')
        shown = review_page(self.config, FailedList(self.config), page=3, per_page=10)
        self.assertEqual(([movie['file'] for movie in shown.movies], shown.total, shown.pages), (['20.mp4', '21.mp4', '22.mp4'], 23, 3))
        self.assertEqual(review_page(self.config, FailedList(self.config), page=99, per_page=10).page, 3)
        self.assertEqual(len(self.names(per_page=5000)), 20)

    def test_marks(self, _):
        for name in 'abcd':
            self.movie(f'{name}.mp4')
        marks = {'a.mp4': {'size': 5, 'choice': 'scene'}, 'b.mp4': {'size': 5, 'choice': 'none'}, 'c.mp4': {'size': 4, 'choice': 'delete'}, 'gone.mp4': {'size': 5, 'choice': 'scene'}}
        self.assertEqual(self.names(marks=marks, show='marked'), ['a.mp4'])
        self.assertEqual(self.names(marks=marks, show='none'), ['b.mp4'])
        self.assertEqual(self.names(marks=marks, show='open'), ['c.mp4', 'd.mp4'])
        self.assertEqual(review_page(self.config, FailedList(self.config), marks=marks).dropped, ['c.mp4', 'gone.mp4'])

    def test_no_files_keep_the_marks(self, _):
        self.assertEqual(review_page(self.config, FailedList(self.config), marks={'a.mp4': {'size': 5, 'choice': 'scene'}}).dropped, [])

    def test_the_list_is_kept_but_not_what_is_gone(self, _):
        files = [self.movie(f'{number:02}.mp4') for number in range(13)]
        listing = FailedList(self.config)
        with patch('namer.web.review.get_failed_files', wraps=review_module.get_failed_files) as read:
            self.assertEqual(len(review_page(self.config, listing, per_page=10, fresh=True).movies), 10)
            for file in files[:2]:
                file.unlink()
            files[5].write_bytes(b'replaced')
            shown = review_page(self.config, listing, per_page=10, marks={'00.mp4': {'size': 5, 'choice': 'scene'}, '05.mp4': {'size': 5, 'choice': 'delete'}})
            self.assertEqual(([movie['file'] for movie in shown.movies][:4], len(shown.movies), shown.total), (['02.mp4', '03.mp4', '04.mp4', '06.mp4'], 10, 10))
            self.assertEqual(shown.dropped, ['00.mp4', '05.mp4'])
            self.assertEqual(read.call_count, 1)

            self.movie('new.mp4')
            with patch.object(review_module, '_OLD_SECONDS', -1):
                listing.get()
            Wait().seconds(10).checking(0.02).until(lambda: 'new.mp4' in [file['file'] for file in listing.get()]).is_true()

    def test_not_mounted_meanwhile(self, _):
        self.movie('a.mp4')
        listing = FailedList(self.config)
        listing.get()
        (self.config.failed_dir / 'a.mp4').unlink()
        self.assertEqual(review_page(self.config, listing, marks={'a.mp4': {'size': 5, 'choice': 'scene'}}).dropped, [])

    def test_damaged_log(self, _):
        self.movie('a.mp4')
        (self.config.failed_dir / 'a_namer.json.gz').write_bytes(b'no log')
        self.assertEqual(review_page(self.config, FailedList(self.config)).movies[0]['candidates'], [])


class StillsTest(ReviewCase):
    def setUp(self):
        super().setUp()
        self.taken = []
        patcher = patch.object(self.config.ffmpeg, 'extract_screenshot', side_effect=self.screenshot)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(stills_module, 'movie_duration', return_value=60)
        patcher.start()
        self.addCleanup(patcher.stop)

    def screenshot(self, file, at, width, lead=0):
        self.taken.append((file.name, at))
        if 'damaged' in file.name:
            raise ValueError('damaged')
        return Image.new('RGB', (width, 360))

    def wait_for(self, stills, file, *expected):
        Wait().seconds(10).checking(0.02).until(lambda: stills.states(file) == list(expected)).is_true()

    def test_taken_once_and_again_for_another_file(self):
        file, stills = self.movie('a.mp4'), Stills(self.config)
        self.assertEqual(stills.states(file), [WAITING] * 3)
        self.wait_for(stills, file, READY, READY, READY)
        self.assertEqual(self.taken, [('a.mp4', 10), ('a.mp4', 30), ('a.mp4', 50)])
        self.wait_for(Stills(self.config), file, READY, READY, READY)
        self.assertEqual(len(self.taken), 3)
        file.write_bytes(b'another')
        self.assertEqual(stills.states(file)[0], WAITING)

    def test_off(self):
        self.config.review_stills = 0
        stills, file = Stills(self.config), self.movie('a.mp4')
        stills.request([file])
        self.assertEqual((stills.states(file), stills.get(file, 0), self.taken), ([], (MISSING, None), []))

    def test_at_most_24(self):
        self.config.review_stills = 500
        self.assertEqual(Stills(self.config).count, 24)

    def test_unreadable_is_not_tried_again(self):
        file, stills = self.movie('damaged.mp4'), Stills(self.config)
        self.wait_for(stills, file, *[MISSING] * 3)
        time.sleep(0.1)
        self.assertEqual(len(self.taken), 3)

    def test_the_page_opened_last_comes_first(self):
        stills = Stills(self.config)
        old, new = [self.movie(f'old{number}.mp4') for number in range(3)], self.movie('new.mp4')
        with patch.object(stills_module, '_WORKERS', 0):
            stills.request(old)
            stills.request([new])
        stills.request([new])
        self.wait_for(stills, new, READY, READY, READY)
        self.assertEqual({name for name, _ in self.taken}, {'new.mp4'})

    def test_clean_up(self):
        stills, kept, gone = Stills(self.config), self.movie('a.mp4'), self.movie('b.mp4')
        root = self.config.database_path / 'stills'
        directories = [root / stills.key(kept), root / stills.key(gone), root / 'not of namer', root / ('f' * 32)]
        for directory in directories:
            directory.mkdir(parents=True)
            os.utime(directory, (1, 1))
        os.utime(directories[3])  # of a movie that has just come
        gone.unlink()
        stills.clean_up()
        self.assertEqual([directory.exists() for directory in directories], [True, False, True, True])
        kept.unlink()
        stills.clean_up()
        self.assertTrue(directories[0].exists(), 'a directory without movies may not be mounted')
        self.config.failed_dir.rmdir()
        stills.clean_up()
        self.assertTrue(directories[0].exists())


class RoutesTest(ReviewCase):
    def setUp(self):
        super().setUp()
        from namer.web.routes import review

        self.stills = Stills(self.config)
        app = Flask(__name__)
        app.register_blueprint(review.get_routes(self.config, self.stills))
        self.client = app.test_client()

    def test_still(self):
        file = self.movie('a.mp4')
        with patch.object(stills_module, '_WORKERS', 0):
            self.assertEqual(self.client.get('/api/v1/still?file=a.mp4&number=0').status_code, 202)
            picture = self.config.database_path / 'stills' / self.stills.key(file) / '0.jpg'
            picture.parent.mkdir(parents=True)
            picture.write_bytes(b'jpg')
            with self.client.get('/api/v1/still?file=a.mp4&number=0') as response:
                self.assertEqual((response.status_code, response.data, response.mimetype), (200, b'jpg', 'image/jpeg'))
            for number in ('3', '-1', 'x', ''):
                self.assertEqual(self.client.get(f'/api/v1/still?file=a.mp4&number={number}').status_code, 404)
            self.assertEqual(self.client.post('/api/v1/stills', json={'files': ['a.mp4', 'gone.mp4', '../x', '/etc/passwd']}).json, {'a.mp4': [READY, WAITING, WAITING], 'gone.mp4': [], '../x': [], '/etc/passwd': []})

    def test_only_files_in_the_failed_dir(self):
        outside = self.dir / 'outside.mp4'
        outside.write_bytes(b'1')
        for file, status in (('../outside.mp4', 403), (outside.as_posix(), 403), ('gone.mp4', 404), ('', 400), ('..\\outside.mp4', 400)):
            self.assertEqual(self.client.get('/api/v1/still', query_string={'file': file, 'number': 0}).status_code, status, file)
            self.assertEqual(self.client.post('/api/v1/review_search', json={'file': file, 'query': 'x'}).status_code, status, file)

    @unittest.skipIf(os.name == 'nt', 'needs symlinks')
    def test_symlink_out_of_the_failed_dir(self):
        (self.dir / 'outside.mp4').write_bytes(b'1')
        (self.config.failed_dir / 'link.mp4').symlink_to(self.dir / 'outside.mp4')
        self.assertEqual(self.client.get('/api/v1/still?file=link.mp4&number=0').status_code, 403)

    def test_search_needs_something_to_search_for(self):
        self.movie('a.mp4')
        self.assertEqual(self.client.post('/api/v1/review_search', json={'file': 'a.mp4', 'query': ' '}).status_code, 400)


class BrowserTest(ReviewCase):
    """The page as it is used, with real movies made by ffmpeg"""

    def setUp(self):
        super().setUp()
        source = self.dir / 'source.mp4'
        ffmpeg.input('testsrc=duration=6:size=320x180:rate=10', f='lavfi').output(str(source), vcodec='libx264', pix_fmt='yuv420p').run(quiet=True, cmd=self.config.ffmpeg.get_ffmpeg_cmd())
        data = source.read_bytes()
        many = [scene(number, 50 - number) for number in range(3, 11)]
        self.movie('one.mp4', [scene(1, 60, duration=6, name='<img src=x onerror="window.hacked=1">'), scene(2, 90), *many], data)
        self.movie('two.mp4', [scene(20, 80)], data)
        self.movie("three's & co.mp4", [scene(30, 70)], data)
        self.movie('four.mp4', None, data)

        self.config.web_root, self.config.host, self.config.port = '/namer', '127.0.0.1', 0
        self.queue = Queue()
        with patch('namer.web.routes.web.get_user_info', return_value=None):
            self.server = NamerWebServer(self.config, self.queue)
        patcher = patch('namer.web.routes.web.get_user_info', return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.browser = default_os_browser(False)
        self.addCleanup(self.browser.quit)
        self.browser.get(f'http://127.0.0.1:{self.server.get_effective_port()}/namer/review')
        self.wait(lambda _: len(self.sections()) == 4)

    def wait(self, condition):
        return WebDriverWait(self.browser, 30, ignored_exceptions=[Exception]).until(condition)

    def sections(self):
        return self.browser.find_elements(By.CSS_SELECTOR, '.review-movie')

    def section(self, file):
        return next(section for section in self.sections() if section.get_attribute('data-file') == file)

    def click(self, file, selector):
        self.browser.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click()", self.section(file).find_element(By.CSS_SELECTOR, selector))

    def count(self):
        return self.browser.find_element(By.CSS_SELECTOR, '#reviewSubmit span').text

    def submit(self):
        self.browser.find_element(By.ID, 'reviewSubmit').click()
        self.wait(lambda _: self.browser.find_element(By.ID, 'reviewConfirmed').is_displayed())
        text = self.browser.find_element(By.CSS_SELECTOR, '#reviewConfirm .modal-body').text
        time.sleep(0.5)  # the dialog moves in
        self.browser.find_element(By.ID, 'reviewConfirmed').click()
        return text

    def test_flow(self):
        # pictures come by themselves, the text of others stays text
        self.wait(lambda _: len(self.browser.find_elements(By.CSS_SELECTOR, '.review-still img')) == 12)
        self.wait(lambda _: self.browser.execute_script("return [...document.querySelectorAll('.review-still img')].slice(0, 3).every(i => i.naturalWidth === 640)"))
        self.assertIsNone(self.browser.execute_script('return window.hacked'))

        # to compare them, those of ThePornDB have the size of the stills
        for width in (1900, 1300, 420):
            self.browser.set_window_size(width, 900)
            sizes = self.browser.execute_script("return ['.review-still', '.review-scene .review-no-picture'].map(s => { const b = document.querySelector(s).getBoundingClientRect(); return [b.width, b.height] })")
            for still, picture in zip(*sizes):
                self.assertAlmostEqual(still, picture, delta=1, msg=f'{width}: {sizes}')

        one = self.section('one.mp4')
        self.assertIn('Site · 2020-01-02', one.text)
        self.assertIn('Suggestion', one.find_element(By.CSS_SELECTOR, '.review-scene').text)
        self.assertEqual(len([card for card in one.find_elements(By.CSS_SELECTOR, '.review-scene') if card.is_displayed()]), 6)
        self.click('one.mp4', '.show-more')
        self.assertEqual(len([card for card in one.find_elements(By.CSS_SELECTOR, '.review-scene') if card.is_displayed()]), 10)

        # marked, taken back, marked again, and still there after the page was loaded again
        self.click('one.mp4', '[data-scene-id="scenes/10"]')
        self.assertEqual(self.count(), '1')
        self.click('one.mp4', '[data-scene-id="scenes/10"]')
        self.assertEqual(self.count(), '0')
        self.click('one.mp4', '[data-scene-id="scenes/10"]')
        self.click('two.mp4', '[data-choice="none"]')
        self.click("three's & co.mp4", '[data-choice="delete"]')
        self.browser.refresh()
        self.wait(lambda _: len(self.sections()) == 4 and self.count() == '2')
        self.assertTrue(self.section('one.mp4').find_element(By.CSS_SELECTOR, '[data-scene-id="scenes/10"]').is_displayed())

        # a search, and back to the scenes of the log
        found = {'files': [{'name_match': 1.0, 'phash_distance': None, 'local_duration': 6, 'looked_up': {'uuid': 'scenes/77', 'type': 'Scene', 'name': 'Found', 'duration': 6}}]}
        with patch('namer.web.routes.review.get_search_results', return_value=found):
            self.click('two.mp4', '.review-search [type="submit"]')
            self.wait(lambda _: 'Found' in self.section('two.mp4').text)
        self.click('two.mp4', '.back')
        self.assertIn('Scene 20', self.section('two.mp4').text)

        # the player
        self.click('two.mp4', '.play')
        self.wait(lambda _: 'file=two.mp4' in self.browser.find_element(By.ID, 'videoPlayerEl').get_attribute('src'))
        self.browser.find_element(By.ID, 'videoPlayerClose').click()

        # namer was updated meanwhile: the page loads itself again, once, and keeps filter and marks
        self.browser.execute_script("document.getElementById('review').dataset.assets = 'old'; window.before = true")
        query = self.browser.find_element(By.ID, 'reviewQuery')
        query.send_keys('w')
        self.wait(lambda _: self.browser.execute_script('return !window.before') and len(self.sections()) == 1)
        self.assertEqual((self.browser.find_element(By.ID, 'reviewQuery').get_attribute('value'), self.count()), ('w', '2'))
        self.browser.execute_script("document.getElementById('review').dataset.assets = 'old'; window.before = true")
        self.browser.find_element(By.ID, 'reviewQuery').send_keys(Keys.BACKSPACE)
        self.wait(lambda _: len(self.sections()) == 4)
        self.assertTrue(self.browser.execute_script('return window.before'))

        # one renamed, one deleted, the others stay
        text = self.submit()
        self.assertIn('1 to be renamed', text)
        self.assertIn('1 to be deleted', text)
        self.wait(lambda _: len(self.sections()) == 2 and self.count() == '0')
        self.assertEqual(self.queue.get_nowait().tpdb_id, 'scenes/10')
        self.assertTrue(self.queue.empty())
        self.assertEqual({path.name for path in self.config.failed_dir.glob('*.mp4')}, {'two.mp4', 'four.mp4'})

        # one that can not be renamed stays, with its mark and a message
        self.click('two.mp4', '[data-scene-id="scenes/20"]')
        with patch('namer.web.routes.api.move_command_files', return_value=None):
            self.submit()
            self.wait(lambda _: 'two.mp4 could not be renamed' in self.browser.find_element(By.ID, 'reviewErrors').text)
        self.assertEqual((len(self.sections()), self.count()), (2, '1'))

        # the connection is lost: nothing is dropped
        self.browser.find_element(By.ID, 'reviewSubmit').click()
        self.wait(lambda _: self.browser.find_element(By.ID, 'reviewConfirmed').is_displayed())
        self.browser.execute_script("window.fetch = () => Promise.reject(new TypeError('offline'))")
        time.sleep(0.5)
        self.browser.find_element(By.ID, 'reviewConfirmed').click()
        self.wait(lambda _: 'connection to namer was lost' in self.browser.find_element(By.ID, 'reviewErrors').text)
        self.assertEqual(self.count(), '1')
        self.assertTrue((self.config.failed_dir / 'two.mp4').is_file())
        shots = os.environ.get('REVIEW_SCREENSHOT')
        if shots:
            self.browser.save_screenshot(shots)


if __name__ == '__main__':
    unittest.main()

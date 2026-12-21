import contextlib
import os
import subprocess
import unittest
import warnings
from platform import system
from unittest import mock

import requests
from loguru import logger
from selenium.webdriver import Chrome, ChromeOptions, Edge, EdgeOptions, Safari
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.safari.service import Service as SafariService
from selenium.webdriver.support import expected_conditions
from selenium.webdriver.support.wait import WebDriverWait

from namer.command import write_log_file
from namer.comparison_results import ComparisonResults
from namer.configuration import NamerConfig
from namer.fileinfo import FileInfo
from namer.videophash import return_perceptual_hash
from namer.watchdog import create_watcher
from test import utils
from test.namer_metadataapi_test import environment
from test.namer_watchdog_test import new_ea
from test.utils import is_debugging, sample_config
from test.web.namer_web_pageobjects import FailedPage
from test.web.parrot_webserver import ParrotWebServer


def chrome_factory(debug: bool) -> WebDriver:
    options = ChromeOptions()
    if (system() == 'Linux' and os.environ.get('DISPLAY') is None) or not debug:
        options.add_argument('--headless')
    if system() != 'Windows' and os.geteuid() == 0:
        options.add_argument('--no-sandbox')

    return Chrome(options=options)


def edge_factory(debug: bool) -> WebDriver:
    options = EdgeOptions()
    if (system() == 'Linux' and os.environ.get('DISPLAY') is None) or not debug:
        options.add_argument('--headless')
    if system() != 'Windows' and os.geteuid() == 0:
        options.add_argument('--no-sandbox')

    webdriver = Edge(options=options)

    return webdriver


def safari_factory(debug: bool) -> WebDriver:
    service = SafariService()
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', category=DeprecationWarning)

        return Safari(service=service)


def default_os_browser(debug: bool) -> WebDriver:
    name = system()
    # ci_str = os.getenv('CI')
    # ci = ci_str.lower() == "true" if ci_str else False
    if name == 'Windows':  # and not ci:
        return edge_factory(debug)
    # until GitHub actions
    # if name in ['Darwin', 'macOS']:
    #    return safari_factory(debug)
    return chrome_factory(debug)


@contextlib.contextmanager  # type: ignore
def make_test_context(config: NamerConfig):
    with environment(config) as (temp_dir, mock_tpdb, config), create_watcher(config) as watcher, default_os_browser(is_debugging()) as browser:
        url = f'http://{config.host}:{watcher.get_web_port()}{config.web_root}/failed'
        browser.get(url)
        yield temp_dir, watcher, browser, mock_tpdb


class UnitTestAsTheDefaultExecution(unittest.TestCase):
    """
    Always test first.
    """

    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def test_webdriver_flow(self: unittest.TestCase):
        """
        Test we can start the app, install, run and control a browser and shut it all down safely.
        """
        config = sample_config()
        config.web = True
        config.web_root = '/namer'
        config.host = '127.0.0.1'
        config.port = 0
        config.allow_delete_files = True
        config.write_nfo = False
        config.min_file_size = 0
        config.write_namer_failed_log = True
        config.del_other_files = True
        config.extra_sleep_time = 1
        with make_test_context(config) as (temp_dir, watcher, browser, mock_tpdb):
            new_ea(config.failed_dir, use_dir=False)
            (
                FailedPage(browser)
                .refresh_items()
                .navigate_to()
                .queue_page()
                .navigate_to()
                .failed_page()
                .items()[0]
                .file_name()
                .is_equal_to('EvilAngel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way!')
                .on_success()
                .file_extension()
                .is_equal_to('MP4')
                .on_success()
                .show_log_modal()
                .log_text()
                .is_equal_to('No results found')
                .on_success()
                # the player opens beside the log, which stays open, also after the player closes
                .play()
                .source()
                .contains('/api/v1/stream?file=')
                .on_success()
                .opened_from()
                .is_open()
                .is_true()
                .on_success()
                .play()
                .close()
                .is_open()
                .is_true()
                .on_success()
                .close()
                .items()[0]
                .show_search_modal()
                .search()
                .play()
                .opened_from()
                .is_open()
                .is_true()
                .on_success()
                .play()
                .close()
                .is_open()
                .is_true()
                .on_success()
                .results()[0]
                .title_text()
                .is_equal_to('Carmela Clutch: Fabulous Anal 3-Way!')
                .on_success()
                .site_text()
                .is_equal_to('Evil Angel')
                .on_success()
                .date_text()
                .is_equal_to('2022-01-03')
                .on_success()
                .performers()[0]
                .is_equal_to('Carmela Clutch')
                .on_success()
                .select()  # returns to failed page
                .assert_has_no_files()
            )

    def test_player_seeks_in_converted_videos(self):
        """
        A mkv is converted while it plays, the browser can not seek in it: the player's own bar starts it again from there.
        """
        config = sample_config()
        config.web = True
        config.web_root = '/namer'
        config.host = '127.0.0.1'
        config.port = 0
        config.min_file_size = 0
        config.target_extensions = ['mp4', 'mkv']
        with make_test_context(config) as (_temp_dir, _watcher, browser, _mock_tpdb):
            # fmt: off
            subprocess.run([
                'ffmpeg', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=25:duration=60',
                '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-g', '25', str(config.failed_dir / 'Site.22.01.01.Name.mkv'),
            ], check=True)
            # fmt: on
            browser.refresh()
            wait = WebDriverWait(browser, 20)
            wait.until(expected_conditions.element_to_be_clickable((By.CSS_SELECTOR, '#filesResult .play'))).click()
            wait.until(expected_conditions.visibility_of_element_located((By.ID, 'videoPlayerSeek')))
            self.assertTrue(browser.find_element(By.ID, 'videoPlayerSeekTime').text.endswith('/ 00:01:00'))
            # it starts by itself and without sound. Switched on, the sound stays on for this video, also after seeking
            video = browser.find_element(By.ID, 'videoPlayerEl')
            wait.until(lambda driver: driver.execute_script('return !arguments[0].paused && arguments[0].currentTime > 0', video))
            self.assertTrue(browser.execute_script('const muted = arguments[0].muted; arguments[0].muted = false; return muted', video))
            browser.execute_script("""
                const bar = document.getElementById('videoPlayerSeekBar')
                bar.value = 30
                bar.dispatchEvent(new Event('input'))
                bar.dispatchEvent(new Event('change'))
            """)
            self.assertIn('&t=30', video.get_attribute('src'))
            # it plays on from there, and the bar counts from there
            wait.until(lambda driver: driver.execute_script('return arguments[0].readyState >= 2 && arguments[0].currentTime > 0.5', video))
            self.assertRegex(browser.find_element(By.ID, 'videoPlayerSeekTime').text, r'^00:00:3\d / 00:01:00$')
            self.assertFalse(browser.execute_script('return arguments[0].muted', video))
            browser.find_element(By.ID, 'videoPlayerClose').click()
            self.assertFalse(browser.find_element(By.ID, 'videoPlayerSeek').is_displayed())
            self.assertTrue(browser.execute_script('return arguments[0].paused', video))
            # the next one is without sound again
            browser.find_element(By.CSS_SELECTOR, '#filesResult .play').click()
            wait.until(lambda driver: driver.execute_script('return !arguments[0].paused && arguments[0].currentTime > 0', video))
            self.assertTrue(browser.execute_script('return arguments[0].muted', video))

    def test_player_shows_hevc_in_every_browser(self):
        """
        Without support for hevc a browser plays the sound to a black picture, and reports no error.
        """
        config = sample_config()
        config.web = True
        config.web_root = '/namer'
        config.host = '127.0.0.1'
        config.port = 0
        config.min_file_size = 0
        config.target_extensions = ['mp4', 'mkv']
        with make_test_context(config) as (_temp_dir, _watcher, browser, _mock_tpdb):
            for name in ('one.mp4', 'two.mkv'):
                # fmt: off
                made = subprocess.run([
                    'ffmpeg', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=25:duration=5',
                    '-c:v', 'libx265', '-preset', 'ultrafast', '-x265-params', 'log-level=error', '-pix_fmt', 'yuv420p', str(config.failed_dir / name),
                ], check=False)
                # fmt: on
                if made.returncode:
                    self.skipTest('this ffmpeg can not make hevc')
            browser.refresh()
            wait = WebDriverWait(browser, 20)
            for name in ('one.mp4', 'two.mkv'):
                with self.subTest(name):
                    wait.until(expected_conditions.element_to_be_clickable((By.CSS_SELECTOR, f'#filesResult .play[data-file="{name}"]'))).click()
                    video = browser.find_element(By.ID, 'videoPlayerEl')
                    supported = browser.execute_script("""return arguments[0].canPlayType('video/mp4; codecs="hvc1.1.6.L93.B0"') !== ''""", video)
                    self.assertEqual('hevc' in video.get_attribute('src').partition('&reencode=')[2], not supported)
                    if not supported:
                        wait.until(lambda driver, element=video: driver.execute_script('return arguments[0].readyState >= 2', element))
                        self.assertEqual(browser.execute_script('return arguments[0].videoWidth', video), 320)
                    browser.find_element(By.ID, 'videoPlayerClose').click()

    def test_refused_and_failed_requests_are_shown(self):
        """
        A file that could not be deleted or renamed stays in the list, and a failed request does not load forever.
        """
        config = sample_config()
        config.web = True
        config.web_root = '/namer'
        config.host = '127.0.0.1'
        config.port = 0
        config.min_file_size = 0
        config.allow_delete_files = True
        config.write_namer_failed_log = True
        api = 'namer.web.routes.api'
        looked_up = {'uuid': 'scenes/1', 'type': 'Scene', 'name': 'Name', 'date': '2022-01-01', 'poster_url': '', 'site': 'Site', 'network': None, 'performers': [], 'duration': None}
        scene = {'looked_up': looked_up, 'name_parts': {}, 'name': 'Name', 'name_match': 90.0, 'phash_distance': None, 'phash_duration': None, 'site_match': True, 'date_match': True}
        with make_test_context(config) as (_temp_dir, _watcher, browser, _mock_tpdb):
            wait = WebDriverWait(browser, 20, poll_frequency=0.05)

            def idle():
                wait.until(lambda driver: driver.execute_script("return document.readyState === 'complete' && !!window.jQuery && window.jQuery.active === 0"))

            def click(selector: str):
                wait.until(lambda driver: driver.execute_script('const e = document.querySelector(arguments[0]); e?.click(); return !!e', selector))

            def files():
                return browser.execute_script("return [...document.querySelectorAll('#filesResult .delete')].map(button => button.dataset.file).sort()")

            def reload():
                browser.refresh()
                wait.until(lambda driver: driver.execute_script("return document.querySelectorAll('#tableButtons button').length > 0"))
                idle()

            for name in ('one.mp4', 'two.mp4'):
                (config.failed_dir / name).write_bytes(b'x')

            for answer in ({'return_value': False}, {'side_effect': OSError('read only')}):
                with self.subTest('delete', **answer), mock.patch(f'{api}.delete_file', **answer) as delete:
                    reload()
                    click('.delete[data-file="one.mp4"]')
                    click('#deleteButton')
                    wait.until(lambda _: delete.called)
                    idle()
                    self.assertEqual(files(), ['one.mp4', 'two.mp4'])
                    self.assertIn('one.mp4', browser.find_element(By.ID, 'actionError').text)

            with self.subTest('rename'), mock.patch(f'{api}.get_search_results', return_value={'file': 'two.mp4', 'files': [scene]}), mock.patch(f'{api}.move_command_files', return_value=None) as move:
                reload()
                click('.match[data-file="two.mp4"]')
                click('#searchForm .search')
                click('#searchResults .rename')
                wait.until(lambda _: move.called)
                idle()
                self.assertEqual(files(), ['one.mp4', 'two.mp4'])
                self.assertIn('two.mp4', browser.find_element(By.ID, 'actionError').text)

            for function, clicks, result in (
                ('get_search_results', ('.match', '#searchForm .search'), '#searchResults .modal-body'),
                ('get_phash_results', ('.match', '#searchForm .phash'), '#searchResults .modal-body'),
                ('read_failed_log_file', ('.log',), '#logFile .modal-body'),
                ('get_failed_files', ('#refreshFiles',), '#filesResult'),
            ):
                with self.subTest(function), mock.patch(f'{api}.{function}', side_effect=RuntimeError('broken')) as broken:
                    reload()
                    for selector in clicks:
                        click(selector)
                    wait.until(lambda _: broken.called)
                    idle()
                    self.assertEqual(browser.execute_script("return document.querySelectorAll(arguments[0] + ' .progress').length", result), 0)
                    self.assertEqual(browser.execute_script("return document.querySelectorAll(arguments[0] + ' .alert-danger').length", result), 1)

            with self.subTest('delete works'):
                reload()
                click('.delete[data-file="one.mp4"]')
                click('#deleteButton')
                wait.until(lambda _: files() == ['two.mp4'])
                self.assertFalse((config.failed_dir / 'one.mp4').exists())
                self.assertEqual(browser.find_elements(By.ID, 'actionError'), [])

    def test_list_with_all_columns(self):
        """
        The rows beyond the first ten are hidden only until the table is set up, and the name has room beside all columns.
        """
        config = sample_config()
        config.web = True
        config.web_root = '/namer'
        config.host = '127.0.0.1'
        config.port = 0
        config.min_file_size = 0
        config.allow_delete_files = True
        config.write_namer_failed_log = config.add_columns_from_log = config.add_complete_column = True
        with make_test_context(config) as (_temp_dir, _watcher, browser, _mock_tpdb):
            wait = WebDriverWait(browser, 20, poll_frequency=0.05)
            browser.set_window_size(1600, 1000)
            fileinfo = FileInfo()
            fileinfo.hashes = return_perceptual_hash(558, '0123456789abcdef', 'd099e6d140d896b4')
            for number in range(30):
                movie = config.failed_dir / f'Site.2022.01.01.A.Title.As.Long.As.They.Usually.Are.{number:02d}.mp4'
                movie.write_bytes(b'x')
                write_log_file(movie, ComparisonResults([], fileinfo), config)

            def rows():
                return browser.execute_script("return [...document.querySelectorAll('#failed tbody tr')].filter(row => row.offsetHeight > 0).length")

            def ready(driver):
                return driver.execute_script("return document.querySelectorAll('#tableButtons button').length > 0 && !!document.querySelector('#failed') && window.jQuery.active === 0")

            browser.refresh()
            wait.until(ready)
            self.assertEqual(rows(), 10)
            browser.execute_script("const e = document.querySelector('.dt-length select'); e.value = '25'; e.dispatchEvent(new Event('change', {bubbles: true}))")
            wait.until(lambda _: rows() == 25)
            browser.refresh()
            wait.until(ready)
            self.assertEqual(rows(), 25)
            self.assertGreater(browser.execute_script("return document.querySelector('#failed tbody td').offsetWidth"), 110)  # 72 before
            self.assertEqual(browser.execute_script("return new Set([...document.querySelectorAll('#failed tbody tr:first-child .btn')].map(button => button.offsetTop)).size"), 1)  # the buttons are side by side
            browser.execute_script("document.querySelector('#failed').remove(); document.querySelector('#refreshFiles').click()")
            wait.until(ready)
            self.assertEqual(rows(), 25)

            def headers():
                return browser.execute_script("return [...document.querySelectorAll('#failed thead th')].map(th => th.textContent.trim()).filter(Boolean)")

            # the two hash columns are hidden at every start, they can be shown for the while
            self.assertEqual(headers(), ['File Name', 'Extension', 'Date', 'Completed', 'Size', 'Percentage', 'Duration'])
            browser.find_element(By.CSS_SELECTOR, '#tableButtons button').click()
            wait.until(lambda driver: driver.execute_script("return [...document.querySelectorAll('.dt-button-collection .dt-button')].some(b => b.textContent.trim() === 'PHash')"))
            browser.execute_script("[...document.querySelectorAll('.dt-button-collection .dt-button')].find(b => b.textContent.trim() === 'PHash').click()")
            wait.until(lambda _: 'PHash' in headers())
            browser.refresh()
            wait.until(ready)
            self.assertEqual(headers(), ['File Name', 'Extension', 'Date', 'Completed', 'Size', 'Percentage', 'Duration'])

    def test_parrot(self):
        with ParrotWebServer() as parrot:
            parrot.set_response('/test?', bytearray('response', 'utf-8'))
            url = parrot.get_url()

            headers = {
                'Authorization': 'Bearer token',
                'Content-Type': 'application/json',
                'Accept': 'application/json',
                'User-Agent': 'namer-1',
            }
            with requests.request('GET', f'{url}test', headers=headers) as response:
                response.raise_for_status()
                self.assertEqual(response.text, 'response')

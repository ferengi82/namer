"""
Tests of the log page: what is kept, what is sent, and the page in a browser.
"""

import os
import unittest
from queue import Queue
from unittest.mock import patch

from flask import Flask
from loguru import logger
from selenium.webdriver.common.by import By
from selenium.webdriver.support.wait import WebDriverWait

from namer.web.logs import RecentLog
from namer.web.routes import log as log_routes
from namer.web.server import NamerWebServer
from test.utils import sample_config
from test.web.namer_web_test import default_os_browser


class LogCase(unittest.TestCase):
    def setUp(self):
        self.log = RecentLog(5)
        handler = logger.add(self.log.write, format='{message}', level='INFO', diagnose=False)
        self.addCleanup(logger.remove, handler)


class RecentLogTest(LogCase):
    def texts(self, *args):
        return [entry['text'] for entry in self.log.after(*args)['entries']]

    def test_only_what_is_new(self):
        logger.info('one')
        logger.debug('not of this level')
        logger.warning('two {}', '<b>')
        answer = self.log.after()
        self.assertEqual([(entry['level'], entry['text']) for entry in answer['entries']], [('INFO', 'one'), ('WARNING', 'two <b>')])
        self.assertEqual(self.texts(answer['last'], answer['run']), [])
        logger.info('three')
        self.assertEqual(self.texts(answer['last'], answer['run']), ['three'])

    def test_the_oldest_are_dropped(self):
        run = self.log.after()['run']
        for number in range(8):
            logger.info(str(number))
        self.assertEqual(self.texts(), ['3', '4', '5', '6', '7'])
        self.assertEqual(self.texts(1, run), ['3', '4', '5', '6', '7'])
        self.assertEqual(self.texts(6, run), ['6', '7'])

    def test_after_a_restart_everything(self):
        logger.info('one')
        self.assertEqual(self.texts(1, 'an earlier run'), ['one'])
        self.assertEqual(self.texts(99, self.log.after()['run']), ['one'])
        self.assertEqual(self.texts(-1, self.log.after()['run']), ['one'])

    def test_stack_trace_without_values(self):
        token = 'secret' + 'value'
        try:
            raise ValueError(len(token))
        except ValueError:
            logger.exception('failed')
        self.assertIn('ValueError: 11', self.texts()[0])
        self.assertNotIn('secretvalue', self.texts()[0])

    def test_route(self):
        app = Flask(__name__)
        app.register_blueprint(log_routes.get_routes(self.log))
        logger.info('one')
        client = app.test_client()
        answer = client.get('/api/v1/log').json
        self.assertEqual(answer['entries'][0]['text'], 'one')
        self.assertEqual(client.get(f'/api/v1/log?after={answer["last"]}&run={answer["run"]}').json['entries'], [])
        self.assertEqual(len(client.get('/api/v1/log?after=x').json['entries']), 1)


class BrowserTest(unittest.TestCase):
    def test_flow(self):
        log = RecentLog()
        # the server writes messages as well
        handler = logger.add(log.write, format='{message}', level='INFO', filter=lambda record: record['name'] == __name__)
        self.addCleanup(logger.remove, handler)
        config = sample_config()
        config.web_root, config.host, config.port = '/namer', '127.0.0.1', 0
        for patcher in (patch('namer.web.routes.web.get_user_info', return_value=None), patch.object(log_routes.get_routes, '__defaults__', (log,))):
            patcher.start()
            self.addCleanup(patcher.stop)
        for number in range(100):
            logger.info('Processing: movie {}.mp4', number)
        logger.warning('<img src=x onerror="window.hacked=1">')

        server = NamerWebServer(config, Queue())
        server.start()
        self.addCleanup(server.stop)
        browser = default_os_browser(False)
        self.addCleanup(browser.quit)
        browser.get(f'http://127.0.0.1:{server.get_effective_port()}/namer/log')

        def wait(condition):
            WebDriverWait(browser, 30, ignored_exceptions=[Exception]).until(lambda _: condition())

        def state():
            return browser.find_element(By.ID, 'logState').text

        def at_end():
            return browser.execute_script("const b = document.getElementById('logEntries'); return b.scrollHeight - b.scrollTop - b.clientHeight < 5")

        wait(lambda: '101 of 101' in state())
        self.assertTrue(at_end())
        self.assertIsNone(browser.execute_script('return window.hacked'))

        # comes by itself
        logger.error('something new')
        wait(lambda: '102 of 102' in state())
        self.assertIn('something new', browser.find_element(By.ID, 'logEntries').text)
        self.assertTrue(at_end())
        shots = os.environ.get('LOG_SCREENSHOT')
        if shots:
            browser.save_screenshot(shots)

        # who scrolled up is not moved
        browser.execute_script("document.getElementById('logEntries').scrollTop = 0")
        logger.info('later')
        wait(lambda: '103 of 103' in state())
        self.assertEqual(browser.execute_script("return document.getElementById('logEntries').scrollTop"), 0)

        # filters
        browser.execute_script("const l = document.getElementById('logLevel'); l.value = '30'; l.dispatchEvent(new Event('change', { bubbles: true }))")
        self.assertIn('2 of 103', state())
        browser.find_element(By.ID, 'logQuery').send_keys('SOMETHING')
        self.assertIn('1 of 103', state())

        # paused, then all that came meanwhile
        button = browser.find_element(By.ID, 'logFollow')
        button.click()
        self.assertIn('Paused', state())
        logger.error('something while paused')
        self.assertIn('1 of 103', state())
        button.click()
        wait(lambda: '2 of 104' in state())


if __name__ == '__main__':
    unittest.main()

"""
Requests that need not go out again: site names and the images fetched twice per movie.
"""

import tempfile
import time
import unittest
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
from unittest.mock import MagicMock, patch

from loguru import logger
from PIL import Image

from namer import metadataapi
from namer.__main__ import create_cache_session
from namer.comparison_results import HashType, LookedUpFileInfo, SceneHash
from namer.fileinfo import parse_file_name
from namer.http import Http
from namer.videophash import return_perceptual_hash
from test import utils
from test.utils import sample_config


def _png() -> bytes:
    buffer = BytesIO()
    Image.new('RGB', (4, 4), 'red').save(buffer, 'png')
    return buffer.getvalue()


class RequestSavingsTest(unittest.TestCase):
    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def setUp(self):
        metadataapi._SITE_NAMES.clear()
        metadataapi._RECENT_IMAGES.clear()

    def test_site_name_is_asked_once(self):
        config = sample_config()
        response = MagicMock(ok=True, text='{"data": {"name": "Evil Angel"}}')
        with patch('namer.metadataapi.Http.request', return_value=response) as request:
            self.assertEqual(metadataapi.get_site_name('4448', config), 'Evil Angel')
            self.assertEqual(metadataapi.get_site_name('4448', config), 'Evil Angel')
        request.assert_called_once()

    def test_no_search_by_name_after_a_full_phash_match(self):
        """
        Site, date, title and phash are right: nothing found by name could change that. Without the date it could.
        """
        for file_name, searches in (('Site.22.01.03.Title.Of.It.mp4', 1), ('Site.Title.Of.It.mp4', 2)):
            with self.subTest(file_name):
                config = sample_config()
                phash = return_perceptual_hash(100, '8001020304050607', 'a' * 16)
                info = LookedUpFileInfo()
                info.uuid, info.site, info.date, info.name = 'scenes/1', 'Site', '2022-01-03', 'Title Of It'
                info.hashes = [SceneHash('8001020304050607', HashType.PHASH, 100)]
                with patch.object(metadataapi, '__get_metadataapi_net_info', side_effect=lambda *_: [info]) as asked:
                    found = metadataapi.match(parse_file_name(file_name, config), config, phash)
                self.assertEqual(found.get_match().looked_up.uuid, 'scenes/1')
                self.assertEqual(len([call for call in asked.call_args_list if '?' in call.args[0]]), searches)

    def test_site_names_outlive_a_restart(self):
        """
        Only they do: searches still expire after requests_cache_expire_minutes.
        """
        asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                asked.append(self.path)
                body = b'{"data": {"name": "Evil Angel"}}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):  # pylint: disable=arguments-differ
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            config = sample_config()
            config.override_tpdb_address = f'http://127.0.0.1:{server.server_port}'
            with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
                for _ in range(2):
                    metadataapi._SITE_NAMES.clear()
                    config.cache_session = create_cache_session(Path(tmpdir) / 'namer_cache', timedelta(seconds=1))
                    self.assertEqual(metadataapi.get_site_name('4448', config), 'Evil Angel')
                    Http.get(f'{config.override_tpdb_address}/scenes?parse=a', cache_session=config.cache_session)
                    time.sleep(1.5)
                    config.cache_session.cache.delete(expired=True)  # as at the end of namer
                    config.cache_session.close()
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(sorted(asked), ['/scenes?parse=a', '/scenes?parse=a', '/sites/4448'])

    def test_failed_site_lookup_is_not_kept(self):
        config = sample_config()
        failed = MagicMock(ok=False, status_code=500, content=b'{}')
        with patch('namer.metadataapi.Http.request', return_value=failed) as request:
            self.assertIsNone(metadataapi.get_site_name('4448', config))
            self.assertIsNone(metadataapi.get_site_name('4448', config))
        self.assertEqual(request.call_count, 2)

    def test_poster_for_tags_and_file_is_downloaded_once(self):
        config = sample_config()
        config.image_format = 'png'
        url = 'https://example.com/poster.png'
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            video = Path(tmpdir) / 'movie.mp4'
            video.write_bytes(b'')
            with patch('namer.metadataapi.Http.download_file', side_effect=lambda *args, **kwargs: BytesIO(_png())) as download:
                tag_poster = metadataapi.get_image(url, 'ABC', video, config)
                file_poster = metadataapi.get_image(url, '-poster', video, config)
            download.assert_called_once()
            self.assertIsNotNone(tag_poster)
            self.assertIsNotNone(file_poster)
            if tag_poster and file_poster:
                self.assertEqual(tag_poster.read_bytes(), file_poster.read_bytes())

    def test_download_streams_to_file(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            target = Path(tmpdir) / 'trailer.mp4'
            response = MagicMock(ok=True)
            response.__enter__.return_value = response
            response.iter_content.return_value = iter([b'a' * 10, b'b' * 10])
            with patch.object(Http, 'get', return_value=response):
                self.assertTrue(Http.download_to('https://example.com/t.mp4', target))
            self.assertEqual(target.read_bytes(), b'a' * 10 + b'b' * 10)
            self.assertEqual([path.name for path in Path(tmpdir).iterdir()], ['trailer.mp4'])

    def test_interrupted_download_leaves_nothing(self):
        def broken():
            yield b'a' * 10
            raise ConnectionError('gone')

        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            target = Path(tmpdir) / 'trailer.mp4'
            response = MagicMock(ok=True)
            response.__enter__.return_value = response
            response.iter_content.return_value = broken()
            with patch.object(Http, 'get', return_value=response), self.assertRaises(ConnectionError):
                Http.download_to('https://example.com/t.mp4', target)
            self.assertEqual(list(Path(tmpdir).iterdir()), [])


if __name__ == '__main__':
    unittest.main()

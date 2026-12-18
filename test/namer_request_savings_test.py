"""
Requests that need not go out again: site names and the images fetched twice per movie.
"""

import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from loguru import logger
from PIL import Image

from namer import metadataapi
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
        from namer.http import Http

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
        from namer.http import Http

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

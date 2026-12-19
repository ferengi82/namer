"""
A paused player stops reading, and keeps a thread of the web server until it goes on or is closed.
"""

import http.client
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from queue import Queue

from namer.web.server import NamerWebServer
from test.utils import Wait, sample_config


class PausedPlayerTest(unittest.TestCase):
    def test_web_ui_answers_beside_paused_players(self):
        with tempfile.TemporaryDirectory(prefix='test') as tmpdir:
            config = sample_config()
            config.failed_dir = Path(tmpdir).resolve()
            config.host, config.port, config.web_root = '127.0.0.1', 0, ''
            with open(config.failed_dir / 'movie.mp4', 'wb') as movie:
                movie.truncate(100 * 1024 * 1024)  # more than the server buffers for a connection

            server = NamerWebServer(config, Queue())
            server.start()
            port = server.get_effective_port()
            players = []
            try:
                for _ in range(10):
                    player = socket.create_connection(('127.0.0.1', port), timeout=5)
                    players.append(player)
                    player.sendall(b'GET /api/v1/stream?file=movie.mp4 HTTP/1.1\r\nHost: namer\r\nRange: bytes=0-\r\n\r\n')
                    self.assertIn(b' 206 ', player.recv(100))

                connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                players.append(connection)
                connection.request('GET', '/api/healthcheck')
                self.assertEqual(connection.getresponse().status, 200)
            finally:
                for player in players:
                    player.close()
                server.stop()

    def test_stopped_server_leaves_no_threads(self):
        config = sample_config()
        config.host, config.port, config.web_root = '127.0.0.1', 0, ''
        before = set(threading.enumerate())
        for _ in range(3):
            server = NamerWebServer(config, Queue())
            server.start()
            server.stop()

        Wait().seconds(10).checking(0.1).until(lambda: not set(threading.enumerate()) - before).is_true()


if __name__ == '__main__':
    unittest.main()

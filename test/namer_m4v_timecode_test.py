"""
Movies of the mp4 family that ffmpeg does not simply copy: hevc in m4v, and the timecode track of editing software.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

from namer.ffmpeg import FFMpeg

H264 = ('-c:v', 'libx264', '-pix_fmt', 'yuv420p')
HEVC = ('-c:v', 'libx265', '-x265-params', 'log-level=error', '-tag:v', 'hvc1')


def _movie(target: Path, *args: str) -> Path:
    """German sound first, English second"""
    # fmt: off
    subprocess.run([
        'ffmpeg', '-nostdin', '-loglevel', 'error', '-y',
        '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=25:duration=2',
        '-f', 'lavfi', '-i', 'sine=duration=2', '-f', 'lavfi', '-i', 'sine=frequency=880:duration=2',
        '-map', '0', '-map', '1', '-map', '2', '-c:a', 'aac', '-metadata:s:a:0', 'language=ger', '-metadata:s:a:1', 'language=eng',
        *args, str(target),
    ], check=True)
    # fmt: on
    return target


def _timecode(file: Path) -> str:
    args = ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream_tags=timecode', '-of', 'csv=p=0', str(file)]
    return subprocess.run(args, capture_output=True, text=True, check=True).stdout.strip()


class M4vAndTimecodeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.ffmpeg = FFMpeg()

    def _language(self, file: Path) -> str:
        return self.ffmpeg.ffprobe(file).get_default_audio_stream().tags_language

    def test_audio_language_beside_a_timecode_track(self):
        for name in ('movie.mp4', 'movie.m4v'):
            with self.subTest(name):
                # only the mov and mp4 muxer write the track
                movie = _movie(self.dir / name, *H264, '-timecode', '01:00:00:00', '-f', 'mp4')
                self.assertEqual(self._language(movie), 'ger')
                self.assertTrue(self.ffmpeg.update_audio_stream_if_needed(movie, 'eng'))
                self.assertEqual(self._language(movie), 'eng')
                self.assertEqual(len(self.ffmpeg.ffprobe(movie).get_all_streams()), 3)
                self.assertEqual(_timecode(movie), '01:00:00:00')
                self.assertEqual([file.name for file in self.dir.glob('*.namer-part')], [])

    def test_audio_language_of_hevc_in_m4v(self):
        movie = _movie(self.dir / 'movie.m4v', *HEVC, '-f', 'mp4')
        self.assertTrue(self.ffmpeg.update_audio_stream_if_needed(movie, 'eng'))
        self.assertEqual(self._language(movie), 'eng')

    def test_hevc_is_copied_into_m4v(self):
        movie = _movie(self.dir / 'movie.mkv', *HEVC[:-2])
        self.assertTrue(self.ffmpeg.convert(movie, self.dir / 'movie.m4v'))
        self.assertEqual(self.ffmpeg.ffprobe(self.dir / 'movie.m4v').get_default_video_stream().codec_name, 'hevc')

    def test_an_existing_output_is_no_success(self):
        movie = _movie(self.dir / 'movie.mp4', *H264)
        left_over = self.dir / 'other.mp4'
        left_over.write_bytes(b'left over')
        success, _ = self.ffmpeg._run_ffmpeg(['-i', str(movie), '-c', 'copy', str(left_over)])
        self.assertFalse(success)


if __name__ == '__main__':
    unittest.main()

"""
The phash of movies whose sound goes on after the picture has ended: 25 screenshots spread over the length of the file,
the last of them found nothing, and there was no phash at all.
"""

import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ffmpeg

from namer.ffmpeg import FFMpeg
from namer.namer import calculate_phash
from namer.videophash import return_perceptual_hash
from namer.videophash.videophash import VideoPerceptualHash
from test.utils import sample_config


class PhashLengthTest(unittest.TestCase):
    def setUp(self):
        # pylint: disable=consider-using-with
        tmpdir = tempfile.TemporaryDirectory(prefix='test')
        self.addCleanup(tmpdir.cleanup)
        self.dir = Path(tmpdir.name)
        self.ffmpeg = FFMpeg()
        self.phash = VideoPerceptualHash(self.ffmpeg)

    def _movie(self, name: str, sound_seconds: int, *options: str) -> Path:
        movie = self.dir / name
        # fmt: off
        subprocess.run([
            'ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=320x240:rate=25:duration=20',
            '-f', 'lavfi', '-i', f'sine=duration={sound_seconds}', '-c:v', 'libx264', '-g', '25', '-pix_fmt', 'yuv420p', '-c:a', 'aac', *options, str(movie),
        ], check=True)
        # fmt: on
        return movie

    def test_sound_longer_than_the_picture(self):
        # flac: aac starts before the picture, which then begins some hundredths later in mkv, and with it other pictures are taken
        longer = {'mp4': self._movie('longer.mp4', 60, '-c:a', 'flac', '-strict', '-2')}
        for name, options in (('clean.mp4', ['-map', '0:v']), ('longer.mkv', ['-map', '0'])):
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(longer['mp4']), *options, '-c', 'copy', str(self.dir / name)], check=True)
        longer['mkv'] = self.dir / 'longer.mkv'
        clean = self.phash.get_hashes(self.dir / 'clean.mp4')
        self.assertIsNotNone(clean)
        for suffix, movie in longer.items():
            with self.subTest(suffix):
                found = self.phash.get_hashes(movie)
                self.assertIsNotNone(found)
                self.assertEqual(str(found.phash), str(clean.phash))
                self.assertEqual((clean.duration, found.duration), (20, 60))  # the length of the file, as others send it

    def test_length_of_the_file_stays_the_rule(self):
        """Stash spreads them over the file: where that works nothing changes, else the phash would differ from its."""
        movie = self._movie('slightly.mp4', 21)
        with mock.patch.object(self.ffmpeg, 'extract_screenshot', wraps=self.ffmpeg.extract_screenshot) as taken:
            found = self.phash.get_hashes(movie)
        self.assertEqual(int(found.duration), 21)
        self.assertEqual(taken.call_count, 25)
        self.assertAlmostEqual(min(call.args[1] for call in taken.call_args_list), 0.05 * 21, places=1)

    def test_cut_off_movie_has_no_phash_and_is_not_tried_twice(self):
        movie = self._movie('cut.mp4', 20, '-movflags', '+faststart')
        data = movie.read_bytes()
        movie.write_bytes(data[: len(data) // 2])
        with mock.patch.object(self.ffmpeg, 'extract_screenshot', wraps=self.ffmpeg.extract_screenshot) as taken:
            self.assertIsNone(self.phash.get_hashes(movie))
        self.assertEqual(taken.call_count, 25)


    def test_a_screenshot_that_failed_once_is_taken_again(self):
        # 8k movies had no phash while others took theirs: one of the 25 ffmpeg processes had failed
        movie = self._movie('once.mp4', 20)
        expected = str(self.phash.get_hashes(movie).phash)
        take, failed = self.ffmpeg.extract_screenshot, []

        def once(file, time, *args):
            if len(failed) < 2 and time > 10:
                failed.append(time)
                raise ffmpeg.Error('ffmpeg', b'', b'Cannot allocate memory')
            return take(file, time, *args)

        with mock.patch.object(self.ffmpeg, 'extract_screenshot', side_effect=once) as taken:
            found = VideoPerceptualHash(self.ffmpeg).get_hashes(movie)
        self.assertEqual(str(found and found.phash), expected)
        self.assertEqual(taken.call_count, 27)

    def test_failing_again_gives_no_phash(self):
        movie = self._movie('always.mp4', 20)
        take = self.ffmpeg.extract_screenshot

        def always(file, time, *args):
            if 10 < time < 12:
                raise ffmpeg.Error('ffmpeg', b'', b'something\nInvalid data found when processing input\n')
            return take(file, time, *args)

        with mock.patch.object(self.ffmpeg, 'extract_screenshot', side_effect=always), mock.patch('namer.videophash.videophash.logger') as log:
            self.assertIsNone(VideoPerceptualHash(self.ffmpeg).get_hashes(movie))
        self.assertIn('Invalid data found when processing input', str(log.warning.call_args))

    def test_picture_written_although_ffmpeg_7_reports_an_error(self):
        # ffmpeg 7 ends with an error when more than 2/3 of the pictures it decoded to reach the one asked for were
        # damaged ('Decode error rate 0.99 exceeds maximum 0.67'), after it wrote that one; ffmpeg 6 does not
        movie = self._movie('damaged.mp4', 20)
        picture = self.ffmpeg.extract_screenshot(movie, 5.0, 160)
        written = io.BytesIO()
        picture.save(written, format='BMP')
        refused = ffmpeg.Error('ffmpeg', written.getvalue(), b'Decode error rate 0.998 exceeds maximum 0.666667\nConversion failed!\n')
        with mock.patch.object(ffmpeg.nodes.OutputStream, 'run', side_effect=refused):
            self.assertEqual(self.ffmpeg.extract_screenshot(movie, 5.0, 160).tobytes(), picture.tobytes())
        nothing = ffmpeg.Error('ffmpeg', b'', b'moov atom not found\n')
        with mock.patch.object(ffmpeg.nodes.OutputStream, 'run', side_effect=nothing), self.assertRaises(ffmpeg.Error):
            self.ffmpeg.extract_screenshot(movie, 5.0, 160)

class PhashToolFallbackTest(unittest.TestCase):
    """The videohashes tool finds no phash for some movies the built-in generator can read"""

    def _calculate(self, use_alt: bool, first, second):
        config = sample_config()
        config.use_database = False
        config.use_alt_phash_tool = use_alt
        with mock.patch.object(config, 'vph') as tool, mock.patch.object(config, 'vph_alt') as built_in:
            tool.get_hashes.return_value, built_in.get_hashes.return_value = first, second
            return calculate_phash(Path('movie.mp4'), config), tool.get_hashes.call_count, built_in.get_hashes.call_count

    def test_built_in_generator_helps_out(self):
        found = return_perceptual_hash(60, '88982eebd3552d9c', 'ae547a6b1d8488bc')
        self.assertEqual(self._calculate(False, None, found), (found, 1, 1))
        self.assertEqual(self._calculate(False, found, None), (found, 1, 0))
        self.assertEqual(self._calculate(True, None, None), (None, 0, 1))


if __name__ == '__main__':
    unittest.main()

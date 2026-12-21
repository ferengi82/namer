"""
Tests for namer_file_parser.py
"""

import io
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from loguru import logger

from namer.configuration_utils import to_site_abbreviation
from namer.fileinfo import parse_file_name
from namer.command import make_command
from test import utils
from test.utils import environment, sample_config

REGEX_TOKEN = '{_site}{_sep}{_optional_date}{_ts}{_name}{_dot}{_ext}'


class UnitTestAsTheDefaultExecution(unittest.TestCase):
    """
    Always test first.
    """

    def __init__(self, method_name='runTest'):
        super().__init__(method_name)

        if not utils.is_debugging():
            logger.remove()

    def test_parse_file_name(self):
        """
        Test standard name parsing.
        """
        name = parse_file_name('EvilAngel.22.01.03.Carmela.Clutch.Fabulous.Anal.3-Way.XXX.mp4', sample_config())
        self.assertEqual(name.site, 'EvilAngel')
        self.assertEqual(name.date, '2022-01-03')
        self.assertEqual(name.name, 'Carmela Clutch Fabulous Anal 3-Way')
        self.assertEqual(name.trans, False)
        self.assertEqual(name.extension, 'mp4')

    def test_parse_short_and_long_extensions(self):
        """
        Two letter extensions (mpeg-ts) parse too, and a literal '.' in a parser template does not eat the extension.
        """
        for filename, extension in (('EvilAngel.22.01.03.Carmela.Clutch.XXX.1080p.ts', 'ts'), ('EvilAngel.22.01.03.Carmela.Clutch.m2ts', 'm2ts')):
            name = parse_file_name(filename, sample_config())
            self.assertEqual(name.site, 'EvilAngel')
            self.assertEqual(name.date, '2022-01-03')
            self.assertEqual(name.name, 'Carmela Clutch')
            self.assertEqual(name.extension, extension)

        config = sample_config()
        config.name_parser = '{_site} - {_ts}{_name}.{_ext}'
        name = parse_file_name('EvilAngel - Carmela Clutch.mp4', config)
        self.assertEqual(name.name, 'Carmela Clutch')
        self.assertEqual(name.extension, 'mp4')

    def test_source_filename_available_when_parser_does_not_match(self):
        """
        Unparseable filenames may still match via perceptual hash.
        Their original names must remain usable in output templates.
        """
        from namer.comparison_results import LookedUpFileInfo

        filename = 'mystery.mp4'
        config = sample_config()
        parsed = parse_file_name(filename, config)
        self.assertIsNone(parsed.name)
        self.assertEqual(parsed.extension, 'mp4')
        self.assertEqual(parsed.source_file_name, filename)
        self.assertEqual(parsed.source_file_stem, 'mystery')

        metadata = LookedUpFileInfo()
        metadata.name = 'Matched Scene Title'
        metadata.site = 'Example Studio'
        metadata.original_parsed_filename = parsed
        self.assertEqual(metadata.new_file_name('{name}', config), 'Matched Scene Title')
        self.assertEqual(
            metadata.new_file_name('{full_site}/{source_file_name}', config),
            'Example Studio/mystery.mp4',
        )

    def test_source_filename_unchanged_when_parser_matches(self):
        """Valid filename parsing still exposes the original filename."""
        filename = 'EvilAngel.22.01.03.Carmela.Clutch.Fabulous.Anal.3-Way.XXX.mp4'
        parsed = parse_file_name(filename, sample_config())
        self.assertEqual(parsed.site, 'EvilAngel')
        self.assertEqual(parsed.name, 'Carmela Clutch Fabulous Anal 3-Way')
        self.assertEqual(parsed.source_file_name, filename)
        self.assertEqual(parsed.source_file_stem, filename[:-4])

    def test_parse_file_name_interesting_site(self):
        """
        Test standard name parsing.
        """
        name = parse_file_name("Mommy's Girl - 15.04.20 - BTS-Mommy Takes a Squirt.mp4", sample_config())
        self.assertEqual(name.site, "Mommy's Girl")
        self.assertEqual(name.date, '2015-04-20')
        self.assertEqual(name.name, 'BTS-Mommy Takes a Squirt')
        self.assertEqual(name.trans, False)
        self.assertEqual(name.extension, 'mp4')

    def test_parse_file_name_no_date(self):
        """
        Test standard name parsing.
        """
        name = parse_file_name('EvilAngel.Carmela.Clutch.Fabulous.Anal.3-Way.XXX.mp4', sample_config())
        self.assertEqual(name.site, 'EvilAngel')
        self.assertEqual(name.date, None)
        self.assertEqual(name.name, 'Carmela Clutch Fabulous Anal 3-Way')
        self.assertEqual(name.trans, False)
        self.assertEqual(name.extension, 'mp4')

    def test_parse_file_name_no_date_ts_stamp(self):
        """
        Test standard name parsing.
        """
        name = parse_file_name('EvilAngel.TS.Carmela.Clutch.Fabulous.Anal.3-Way.XXX.mp4', sample_config())
        self.assertEqual(name.site, 'EvilAngel')
        self.assertEqual(name.date, None)
        self.assertEqual(name.name, 'Carmela Clutch Fabulous Anal 3-Way')
        self.assertEqual(name.trans, True)
        self.assertEqual(name.extension, 'mp4')

    def test_parse_clean_file_name(self):
        """
        Test standard name parsing.
        """
        name = parse_file_name('Evil Angel - 2022-01-03 - Carmela Clutch Fabulous Anal 3-Way.XXX.mp4', sample_config())
        self.assertEqual(name.site, 'Evil Angel')
        self.assertEqual(name.date, '2022-01-03')
        self.assertEqual(name.name, 'Carmela Clutch Fabulous Anal 3-Way')
        self.assertEqual(name.trans, False)
        self.assertEqual(name.extension, 'mp4')

    def test_parse_file_name_with_trans(self):
        """
        Test parsing a name with a TS tag after the date, uncommon, but not unheard of.
        """
        name = parse_file_name('EvilAngel.22.01.03.TS.Carmela.Clutch.Fabulous.Anal.3-Way.part-1-XXX.mp4', sample_config())
        self.assertEqual(name.site, 'EvilAngel')
        self.assertEqual(name.date, '2022-01-03')
        self.assertEqual(name.name, 'Carmela Clutch Fabulous Anal 3-Way part-1')
        self.assertEqual(name.trans, True)
        self.assertEqual(name.extension, 'mp4')

    def test_parse_file_name_complex_site(self):
        """
        Test parsing a name with a TS tag after the date, uncommon, but not unheard of.
        """
        name = parse_file_name('Twistys Feature Film.16.04.07.aidra.fox.the.getaway.part.1.mp4', sample_config())
        self.assertEqual(name.site, 'Twistys Feature Film')
        self.assertEqual(name.date, '2016-04-07')
        self.assertEqual(name.name, 'aidra fox the getaway part 1')
        self.assertEqual(name.trans, False)
        self.assertEqual(name.extension, 'mp4')

    def test_parse_file_name_c_site(self):
        """
        Test parsing a name with a TS tag after the date, uncommon, but not unheard of.
        """
        name = parse_file_name('BrazzersExxtra - 2021-12-07 - Dr. Polla & The Chronic Discharge Conundrum.mp4', sample_config())
        self.assertEqual(name.site, 'BrazzersExxtra')
        self.assertEqual(name.date, '2021-12-07')
        self.assertEqual(name.name, 'Dr Polla & The Chronic Discharge Conundrum')
        self.assertEqual(name.trans, False)
        self.assertEqual(name.extension, 'mp4')

    def test_xxx_within_a_title(self):
        """
        All after XXX is about the release, but not in 'This Aint an XXX Parody': the title was cut off there.
        """
        for name, title in {
            "White Ghetto - 2010-08-05 - This Aint an XXX Parody It's A Midget Movie.mp4": "This Aint an XXX Parody It's A Midget Movie",
            "POV This - 2013-09-25 - This Isn't Precious - XXX Spoof! (1).mp4": "This Isn't Precious - XXX Spoof! (1)",
            'Mercenary Pictures 2008-04-01 Lex Steele Xxx 10 - Scene 5 Gianna Michaels.mp4': 'Lex Steele Xxx 10 - Scene 5 Gianna Michaels',
            'Pierre Woodman 2012-01-03 Blue Angel - XXXX - forest + 1 boy.mp4': 'Blue Angel - XXXX - forest + 1 boy',
            'Site.22.01.03.Guy.The.XXX.Parody.XXX.1080p.MP4-WRB.mp4': 'Guy The XXX Parody',
        }.items():
            with self.subTest(name):
                self.assertEqual(parse_file_name(name, sample_config()).name.strip(), title)

    def test_xxx_of_a_release(self):
        for after in ('XXX', 'XXX.1080p.MP4-WRB', 'xxx.720p.web.h264-group', 'XXX.WEB-DL.x264', 'XXX.INTERNAL.MP4-P2P', 'XXX.Internal.SD', 'XXX.VERTICAL.HEVC', 'XXX.WebRip', 'XXX.xpost', 'XXX.DVDRip.x264', 'XXX_1080p', 'XXX.VR180.3072p', 'XXX.8K.VR', 'XXX.3 D.6 K.180lr'):
            with self.subTest(after):
                self.assertEqual(parse_file_name(f'EvilAngel.22.01.03.Some.Title.{after}.mp4', sample_config()).name.strip(' _'), 'Some Title')

    def test_a_first_name_is_no_abbreviation(self):
        config = sample_config()
        config.site_abbreviations = to_site_abbreviation('{"ps": "PropertySex"}')
        for name, site in {
            'Ana Foxxx - Adam and Eve.mp4': 'Ana',
            'Ana Foxxx - Holly Randall - 2022-07-12 - BTS.mp4': 'Ana Foxxx - Holly Randall',
            'ana.22.01.03.some.title.mp4': 'AnalAngels',
            'Ana.22.01.03.Some.Title.mp4': 'AnalAngels',
            'Ana - 2022-01-03 - Some Title.mp4': 'AnalAngels',
            'ana.some.title.mp4': 'AnalAngels',
            'CC-Secluded-Hi.mov': 'CzechCasting',
            'ps.22.01.03.some.title.mp4': 'PropertySex',
        }.items():
            with self.subTest(name):
                self.assertEqual(parse_file_name(name, config).site, site)

    def test_parse_file_name_site_abbreviations(self):
        """
        Test parsing a name with a TS tag after the date, uncommon, but not unheard of.
        """
        name = parse_file_name('bex - 2021-12-07 - Dr. Polla & The Chronic Discharge Conundrum.mp4', sample_config())
        self.assertEqual(name.site, 'BrazzersExxtra')
        self.assertEqual(name.date, '2021-12-07')
        self.assertEqual(name.name, 'Dr Polla & The Chronic Discharge Conundrum')
        self.assertEqual(name.trans, False)
        self.assertEqual(name.extension, 'mp4')

    @patch('sys.stdout', new_callable=io.StringIO)
    def test_parse_file(self, mock_stdout):
        """
        Test the main method.
        """
        with environment() as (tmp_dir, _parrot, config):
            temp_dir = Path(tmp_dir)
            test_dir = Path(__file__).resolve().parent
            target_file = temp_dir / 'EvilAngel.22.01.03.Carmela.Clutch.Fabulous.Anal.3-Way.XXX.mp4'
            shutil.copy(test_dir / 'Site.22.01.01.painful.pun.XXX.720p.xpost.mp4', target_file)
            config.min_file_size = 0
            command = make_command(target_file, config)
            self.assertIsNotNone(command)
            if command is not None:
                self.assertIsNotNone(command.parsed_file)
                if command.parsed_file is not None:
                    self.assertEqual(command.parsed_file.site, 'EvilAngel')
                    self.assertEqual(command.parsed_file.date, '2022-01-03')
                    self.assertEqual(command.parsed_file.name, 'Carmela Clutch Fabulous Anal 3-Way')
                    self.assertEqual(command.parsed_file.trans, False)
                    self.assertEqual(command.parsed_file.extension, 'mp4')

    @patch('sys.stdout', new_callable=io.StringIO)
    def test_parse_dir_name(self, mock_stdout):
        """
        Test the main method.
        """
        with environment() as (tmp_dir, _parrot, config):
            temp_dir = Path(tmp_dir)
            test_dir = Path(__file__).resolve().parent
            target_file = temp_dir / 'EvilAngel.22.01.03.Carmela.Clutch.Fabulous.Anal.3-Way.XXX.1080p.HEVC.x265.PRT[XvX]-xpost' / 'EvilAngel.22.01.03.Carmela.Clutch.Fabulous.Anal.3-Way.XXX.mp4'
            target_file.parent.mkdir()
            shutil.copy(test_dir / 'Site.22.01.01.painful.pun.XXX.720p.xpost.mp4', target_file)
            config.min_file_size = 0
            config.prefer_dir_name_if_available = True
            command = make_command(target_file.parent, config)
            self.assertIsNotNone(command)
            if command is not None:
                self.assertIsNotNone(command.parsed_file)
                if command.parsed_file is not None:
                    self.assertEqual(command.parsed_file.site, 'EvilAngel')
                    self.assertEqual(command.parsed_file.date, '2022-01-03')
                    self.assertEqual(command.parsed_file.name, 'Carmela Clutch Fabulous Anal 3-Way')
                    self.assertEqual(command.parsed_file.trans, False)
                    self.assertEqual(command.parsed_file.extension, 'mp4')


    def test_invisible_characters_and_other_spaces(self):
        """A zero width space stayed in the title and was searched for, a no-break space was no separator"""
        config = sample_config()
        expected = ('Site', '2020-01-01', 'Title Two')
        for name in ('Site - 2020-01-01 - Title\u200b Two.mp4', 'Site\u00a0-\u00a02020-01-01\u00a0-\u00a0Title Two.mp4', '\ufeffSite - 2020-01-01 - Title Two\u2060.mp4', 'Site\u2009-\u20092020-01-01 - Title\u202fTwo.mp4'):
            with self.subTest(repr(name)):
                found = parse_file_name(name, config)
                self.assertEqual((found.site, found.date, found.name), expected)
        found = parse_file_name('OF.FakeTruckDriver.Lily.Phillips.Gangbang.\u200b2025.1080p..mp4', config)
        self.assertNotIn('\u200b', found.name)
        # en and em dashes as separators: 'Site \u2013' and '\u2013 Title' were read
        for name in ('Site \u2013 2020-01-01 \u2013 Title Two.mp4', 'Site \u2014 2020-01-01 \u2014 Title Two.mp4', 'Site\u20132020-01-01\u2013Title Two.mp4'):
            with self.subTest(repr(name)):
                found = parse_file_name(name, config)
                self.assertEqual((found.site, found.date, found.name), expected)
        # a dash in the title stays
        self.assertEqual(parse_file_name('Site - 2020-01-01 - After School \u2013 Blonde.mp4', config).name, 'After School \u2013 Blonde')

if __name__ == '__main__':
    unittest.main()

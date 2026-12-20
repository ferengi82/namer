"""
Dates the name parser does not expect where they are: in front, at the end, in brackets, or with the day first.
"""

import unittest

from namer.fileinfo import parse_file_name
from test.utils import sample_config

OLD_PARSER = '{_site}{_sep}{_optional_date}{_ts}{_name}{_dot}{_ext}'  # still in many configs


class DateAnywhere(unittest.TestCase):
    def check(self, name: str, *expected):
        for parser in (sample_config().name_parser, OLD_PARSER):
            with self.subTest(name, parser=parser):
                config = sample_config()
                config.name_parser = parser
                info = parse_file_name(name, config)
                self.assertEqual((info.site, info.date, info.name, info.extension), (*expected, 'mp4'))
                self.assertEqual(info.source_file_name, name)

    def test_in_front(self):
        self.check('2020.01.18 - Some Title [Jane.Doe].mp4', None, '2020-01-18', 'Some Title [Jane Doe]')
        self.check('2020-11-02 Some Title.mp4', None, '2020-11-02', 'Some Title')
        self.check('24.09.2026.Some.Title.mp4', None, '2026-09-24', 'Some Title')

    def test_at_the_end(self):
        self.check('Site.Jane.Doe.Some.Title.2017-01-05.mp4', 'Site', '2017-01-05', 'Jane Doe Some Title')
        self.check('Site-Jane.Doe..23.05.2026.mp4', 'Site', '2026-05-23', 'Jane Doe')

    def test_followed_by_technical_details_only(self):
        self.check('Site.Jane.Doe.Some.Title.2009.10.04.720x540.SD.540p.mp4', 'Site', '2009-10-04', 'Jane Doe Some Title')
        self.check('Site - Some Title 2022-05-27 7680x3840 8K.mp4', 'Site', '2022-05-27', 'Some Title')
        # nothing but the site before the date: there is no title to be found
        self.check('Site.2022.05.27.720x540.SD.mp4', 'Site', '2022-05-27', 'SD')

    def test_in_brackets(self):
        self.check('Site - Some Title (2023-04-15).mp4', 'Site', '2023-04-15', 'Some Title')
        self.check('Site - Some Title [07.10.2015].mp4', 'Site', '2015-10-07', 'Some Title')

    def test_month_first_only_if_it_can_not_be_the_day(self):
        self.check('Site.Title.05.25.2018.mp4', 'Site', '2018-05-25', 'Title')
        self.check('Site.Title.05.06.2018.mp4', 'Site', '2018-06-05', 'Title')

    def test_two_digits_that_can_not_be_the_year_yet(self):
        # no scene is dated 1930, but one of 1998 may be
        self.check('Site.Jane.Doe.Some.Title.30.07.15.mp4', 'Site', '2015-07-30', 'Jane Doe Some Title')
        self.check('Site.30.07.15.Some.Title.mp4', 'Site', '2015-07-30', 'Some Title')
        self.check('Site.98.07.15.Some.Title.mp4', 'Site', '1998-07-15', 'Some Title')

    def test_site_of_several_words_before_the_date(self):
        self.assertEqual(parse_file_name('Some Site Name 2020-03-17.mp4', sample_config()).site, 'Some Site Name')

    def test_usual_names_stay_as_they_are(self):
        self.check('Site.20.01.02.Some.Title.mp4', 'Site', '2020-01-02', 'Some Title')
        self.check('Site.2020.01.02.Some.Title.2021-03-04.mp4', 'Site', '2020-01-02', 'Some Title')
        self.check('Site.Some.Title.mp4', 'Site', None, 'Some Title')

    def test_numbers_that_are_no_date(self):
        for name in ('Site.Title.2018.13.45.mp4', 'Site.Title.12018.10.11.mp4', 'Site.Title.99.99.2018.mp4', 'Site.Title.2020.mp4'):
            config = sample_config()
            config.name_parser = OLD_PARSER
            self.assertIsNone(parse_file_name(name, config).date, name)

    def test_nothing_but_a_date(self):
        self.assertIsNone(parse_file_name('2020-01-18.mp4', sample_config()).name)


if __name__ == '__main__':
    unittest.main()

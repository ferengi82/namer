"""
Parse string in to FileNamePart define in namer_types.
"""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import PurePath
from typing import List, Match, Optional, Pattern, Tuple

from loguru import logger

from namer.configuration import NamerConfig
from namer.videophash import PerceptualHash

DEFAULT_REGEX_TOKENS = '{_site}{_sep}{_optional_date}{_ts}{_name}{_dot}{_ext}'


@dataclass(init=False, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class FileInfo:
    """
    Represents info parsed from a file name, usually of a nzb, named something like:
    'EvilAngel.22.01.03.Carmela.Clutch.Fabulous.Anal.3-Way.XXX.2160p.MP4-GAYME-xpost'
    or
    'DorcelClub.20.12..Aya.Benetti.Megane.Lopez.And.Bella.Tina.2160p.MP4-GAYME-xpost'
    """

    # pylint: disable=too-many-instance-attributes

    site: Optional[str] = None
    """
    Site the file originated from, "DorcelClub", "EvilAngel", etc.
    """
    date: Optional[str] = None
    """
    formatted: YYYY-mm-dd
    """
    trans: bool = False
    """
    If the name originally started with an "TS" or "ts"
    it will be stripped out and placed in a separate location, aids in matching, usable to genre mark content.
    """
    name: Optional[str] = None
    """
    The remained of a file, usually between the date and video markers such as XXX, 4k, etc.   Heavy lifting
    occurs to match this to a scene name, perform names, or a combo of both.
    """
    extension: Optional[str] = None
    """
    The file's extension .mp4 or .mkv
    """
    source_file_name: Optional[str] = None
    """
    What was originally parsed.
    """
    source_file_stem: Optional[str] = None
    """
    What was originally parsed without parsed extension.
    """
    hashes: Optional[PerceptualHash] = None
    """
    File hashes.
    """

    def __str__(self) -> str:
        return f"""site: {self.site}
        date: {self.date}
        trans: {self.trans}
        name: {self.name}
        extension: {self.extension}
        original full name: {self.source_file_name}
        original full stem: {self.source_file_stem}
        hashes: {self.hashes.to_dict() if self.hashes else None}
        """


# Separators at the ends of site and title: the hyphen, and en and em dash, which some write instead
_DASHES = '-\u2013\u2014'


def name_cleaner(name: str, re_cleanup: List[Pattern]) -> str:
    """
    Given the name parts, following a date, but preceding the file extension, attempt to glean
    extra information and discard useless information for matching with the porndb.
    """
    for regex in re_cleanup:
        name = regex.sub('', name)

    name = name.replace('.', ' ')
    name = ' '.join(name.split()).strip(_DASHES).strip()

    return name


def parser_config_to_regex(tokens: str) -> Pattern[str]:
    """
    ``{_site}{_sep}{_optional_date}{_ts}{_name}{_dot}{_ext}``

    ``Site - YYYY.MM.DD - TS - name.mkv``

    ```
    _sep            r'[\\.\\- ]+'
    _site           r'(?P<site>[a-zA-Z0-9\\'\\.\\-\\ ]*?[a-zA-Z0-9]*?)'
    _date           r'(?P<year>[0-9]{2}(?:[0-9]{2})?)[\\.\\- ]+(?P<month>[0-9]{2})[\\.\\- ]+(?P<day>[0-9]{2})'
    _optional_date  r'(?:(?P<year>[0-9]{2}(?:[0-9]{2})?)[\\.\\- ]+(?P<month>[0-9]{2})[\\.\\- ]+(?P<day>[0-9]{2})(?:[\\.\\- ]+|(?=\\.[a-zA-Z0-9]{2,4}$)))?'
    _ts             r'((?P<trans>[T|t][S|s])'+_sep+'){0,1}'
    _name           r'(?P<name>(?:.(?![0-9]{2,4}[\\.\\- ][0-9]{2}[\\.\\- ][0-9]{2}))*)'
    _dot            r'\\.'
    _ext            r'(?<![a-zA-Z0-9])(?P<ext>[a-zA-Z0-9]{2,4})$'
    ```
    """

    _sep = r'[\.\- ]+'
    _site = r'(?P<site>.*?)'
    _date = r'(?P<year>[0-9]{2}(?:[0-9]{2})?)[\.\- ]+(?P<month>[0-9]{2})[\.\- ]+(?P<day>[0-9]{2})'
    # the date may be the last part: 'Site.22.01.03.mp4'
    _optional_date = r'(?:(?P<year>[0-9]{2}(?:[0-9]{2})?)[\.\- ]+(?P<month>[0-9]{2})[\.\- ]+(?P<day>[0-9]{2})(?:[\.\- ]+|(?=\.[a-zA-Z0-9]{2,4}$)))?'
    _ts = r'((?P<trans>[T|t][S|s])' + _sep + '){0,1}'
    _name = r'(?P<name>(?:.(?![0-9]{2,4}[\.\- ][0-9]{2}[\.\- ][0-9]{2}))*)'
    _dot = r'\.'
    _ext = r'(?<![a-zA-Z0-9])(?P<ext>[a-zA-Z0-9]{2,4})$'
    regex = tokens.format_map(
        {
            '_site': _site,
            '_date': _date,
            '_optional_date': _optional_date,
            '_ts': _ts,
            '_name': _name,
            '_ext': _ext,
            '_sep': _sep,
            '_dot': _dot,
        }
    )
    return re.compile(regex)


def _to_date(year: str, month: str, day: str) -> Optional[str]:
    """
    As ThePornDB writes it, None if there is no such day. Two digits of a year still to come are from the last century.
    Before 1970 there is hardly any scene: then it is the day, and the year comes last.
    """
    if len(year) == 2 and (date.today().year + 1) % 100 < int(year) < 70 and len(day) == 2:
        day_first = _to_date('20' + day, month, year) if int(day) <= (date.today().year + 1) % 100 else None
        if day_first:
            return day_first

    if len(year) == 2:
        year = ('19' if int(year) > (date.today().year + 1) % 100 else '20') + year

    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def _match_name(regex: Pattern[str], filename: str) -> Optional[Match[str]]:
    """
    Underscores separate nothing in the pattern, they may belong to a title. They are taken as separators only if
    nothing, or no date, is found without that.
    """
    match = regex.search(filename)
    if '_' in filename and not (match and match.groupdict().get('year')):
        separated = regex.search(filename.replace('_', '.'))
        if separated and (not match or separated.groupdict().get('year')):
            return separated

    return match


_FULL_DATE = re.compile(
    r'[(\[]?(?<!\d)(?:(?P<year>(?:19|20)\d\d)[.\-_ ]{1,3}(?P<month>\d\d)[.\-_ ]{1,3}(?P<day>\d\d)'
    r'|(?P<first>\d\d)[.\-_ ]{1,3}(?P<second>\d\d)[.\-_ ]{1,3}(?P<last>(?:19|20)\d\d))(?!\d)[)\]]?'
)


def _find_date(stem: str) -> Tuple[Optional[str], str, str]:
    """
    The first date with a year of four digits, and what is before and after it. The day comes before the month, unless
    there is no such month.
    """
    for found in _FULL_DATE.finditer(stem):
        year, month, day, first, second, last = found.group('year', 'month', 'day', 'first', 'second', 'last')
        day_found = _to_date(year, month, day) if year else _to_date(last, second, first) or _to_date(last, first, second)
        if day_found and int(day_found[:4]) <= date.today().year + 1:
            return day_found, stem[: found.start()], stem[found.end() :]

    return None, stem, ''


# What says nothing about the scene, besides what re_cleanup removes
_TECHNICAL = set('sd hd fhd uhd hevc avc av1 h264 h265 x264 x265 aac ac3 mp4 mkv avi wmv web webdl webrip dvdrip vr vr180'.split())


def _is_title(name: Optional[str], namer_config: NamerConfig) -> bool:
    words = re.findall(r'[^\W_]+', name_cleaner(name or '', namer_config.re_cleanup).lower())
    return any(word not in _TECHNICAL for word in words)


def _parse_around_date(regex: Pattern[str], match: Optional[Match[str]], path: PurePath, namer_config: NamerConfig) -> Tuple[Optional[Match[str]], Optional[str], Optional[str]]:
    """
    The pattern expects the date between site and title. Where it is elsewhere, the name is parsed without it.
    Returns the match, the date, and the title if the date is in front (then no site is known).
    """
    groups = match.groupdict() if match else {}
    if groups.get('year'):
        # date at the end, or followed by '720x540.SD' only: all before it was taken for the site. Up to three words may
        # well be one.
        site = groups.get('site') or ''
        if not _is_title(groups.get('name'), namer_config) and (' - ' in site or len(re.findall(r'[^\W_]+', site)) > 3):
            inner = _match_name(regex, site + path.suffix)
            if inner and _is_title(inner.groupdict().get('name'), namer_config):
                return inner, _to_date(groups['year'], groups['month'], groups['day']), None

        return match, None, None

    found, before, after = _find_date(path.stem)
    if not found:
        return match, None, None

    if not re.search(r'[^\W_]', before):
        return match, found, after.strip('.-_ ')

    inner = _match_name(regex, f'{before.rstrip(".-_ ")} {after.strip(".-_ ")}'.rstrip() + path.suffix)
    return (inner, found, None) if inner else (match, None, None)


# Zero width spaces, joiners, direction marks, soft hyphen, BOM: they stayed in the title and were searched for
_INVISIBLE = re.compile('[\u00ad\u200b-\u200f\u2060\ufeff]')
# No-break and other spaces: no separator for the parser
_SPACES = re.compile('[\u00a0\u2000-\u200a\u202f\u205f\u3000]')


def _plain_spaces(name: str) -> str:
    return _SPACES.sub(' ', _INVISIBLE.sub('', name))


def parse_file_name(filename: str, namer_config: NamerConfig) -> FileInfo:
    """
    Given an input name of the form site-yy.mm.dd-some.name.part.1.XXX.2160p.mp4,
    parses out the relevant information in to a structure form.
    """
    filename = replace_abbreviations(filename, namer_config)
    original = filename
    filename = _plain_spaces(filename)
    regex = parser_config_to_regex(namer_config.name_parser)
    path = PurePath(filename)
    file_name_parts = FileInfo()
    file_name_parts.extension = path.suffix[1:]
    file_name_parts.source_file_name = original
    file_name_parts.source_file_stem = PurePath(original).stem
    match, found_date, title = _parse_around_date(regex, _match_name(regex, filename), path, namer_config)
    if title is not None:
        file_name_parts.date = found_date
        file_name_parts.name = name_cleaner(title, namer_config.re_cleanup) or None
    elif match:
        file_name_parts.date = found_date
        if match.groupdict().get('year'):
            file_name_parts.date = _to_date(match.group('year'), match.group('month'), match.group('day'))

        if match.groupdict().get('name'):
            file_name_parts.name = name_cleaner(match.group('name'), namer_config.re_cleanup)

        if match.groupdict().get('site'):
            file_name_parts.site = match.group('site').strip(_DASHES + ' ') or None

        if match.groupdict().get('trans'):
            trans = match.group('trans')
            file_name_parts.trans = bool(trans and trans.strip().upper() == 'TS')

        file_name_parts.extension = match.group('ext')
    else:
        logger.debug('Could not parse target name which may be a file (or directory) name depending on settings and input: {}', filename)

    return file_name_parts


def replace_abbreviations(text: str, namer_config: NamerConfig):
    for abbreviation, full in namer_config.site_abbreviations.items():
        found = abbreviation.match(text)
        if found:
            # 'Ana Foxxx' is a performer and not of AnalAngels: written like a name, it needs a date behind it
            word = found.group().rstrip(' .-')
            if len(word) < 3 or not word.istitle() or text[found.end() : found.end() + 1].isdigit():
                text = abbreviation.sub(full, text, count=1)
            break

    return text

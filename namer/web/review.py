"""
What the review page shows: failed movies, each with the scenes it may be, the most likely first.
"""

import os
import re
import time
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from threading import Lock, Thread
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional

from loguru import logger

from unidecode import unidecode

from namer.comparison_results import _plain
from namer.configuration import NamerConfig
from namer.web.actions import get_failed_files, read_failed_log_file

PAGE_SIZES = (10, 20, 50)
PERFORMER_PICTURES = 3
CLOSE_PHASH = 8
RUNTIME_TOLERANCE = 2
_FRESH_SECONDS = 10
_OLD_SECONDS = 60


@lru_cache(maxsize=1)
def assets_version() -> str:
    """
    Changes with the script and the style sheet: a page left open over an update of namer gets the new HTML, but shows it
    with the old ones
    """
    digest = sha256()
    for file in sorted((Path(__file__).parent / 'public' / 'assets').glob('bundle.min.*')):
        digest.update(file.read_bytes())
    return digest.hexdigest()[:16]


class FailedList:
    """
    Listing 6,000 failed movies takes 5 s, too long for each step from page to page. So the list is kept, and read again in
    the background once it is a minute old. What the page shows of it is looked at again.
    """

    def __init__(self, config: NamerConfig):
        self.__config = config
        self.__files: Optional[List[Dict]] = None
        self.__read_at = 0.0
        self.__reading = Lock()

    def get(self, fresh: bool = False) -> List[Dict]:
        """fresh: when the page is opened, files that came since the last time have to be there"""
        age = time.monotonic() - self.__read_at
        if self.__files is None or (fresh and age > _FRESH_SECONDS):
            with self.__reading:
                self.__read()
        elif age > _OLD_SECONDS and self.__reading.acquire(blocking=False):
            Thread(target=self.__read_in_background, daemon=True).start()

        # the directory is empty while it is not mounted
        return list(self.__files or []) if _has_entries(self.__config) else []

    def drop(self, gone: List[str]):
        if self.__files is not None:
            names = set(gone)
            self.__files = [file for file in self.__files if file['file'] not in names]

    def __read(self):
        self.__files, self.__read_at = [file for file in get_failed_files(self.__config) if file['file']], time.monotonic()

    def __read_in_background(self):
        try:
            self.__read()
        except Exception as error:  # the next one may do
            logger.warning('Could not list the failed files: {}', error)
        finally:
            self.__reading.release()


def _has_entries(config: NamerConfig) -> bool:
    try:
        with os.scandir(config.failed_dir) as entries:
            return next(entries, None) is not None
    except OSError:
        return False


def _is_there(file: str, size: Any, config: NamerConfig) -> bool:
    try:
        return (config.failed_dir / file).stat().st_size == size
    except (OSError, ValueError):
        return False


class Page(NamedTuple):
    movies: List[Dict]
    total: int
    """Movies on all pages"""
    page: int
    pages: int
    dropped: List[str]
    """Marked files that are gone or were replaced"""


def _get(item: Any, name: str) -> Any:
    """Results of a log are objects, those of a search are dictionaries"""
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def names_studio(file: str, studio: Optional[str], parsed: Optional[str] = None) -> bool:
    """
    Whether the file names just this studio: as the one namer read from it (parsed, abbreviations are spelled out there), at
    the beginning of the file or a directory, or between ' - '. A part of its name is not enough: 'Alex' is not 'Alex D'.
    """
    wanted = _plain(studio)
    if not wanted:
        return False
    if _plain(parsed) == wanted:
        return True

    for part in re.split(r'[\\/]', file):
        part = re.sub(r'^(?:\[[^\]]*\]\s*)+', '', part)
        if any(_plain(segment) == wanted for segment in part.split(' - ')):
            return True
        beginning = ''
        for word in re.findall(r'[^\W_]+', re.sub(r"['’`]", '', part)):
            beginning += word
            if _plain(beginning) == wanted:
                return True
            if len(beginning) > len(wanted) + 3:  # 'the' may be missing in one of them
                break
    return False


def _words(text: Optional[str]) -> List[str]:
    return re.findall(r'[^\W_]+', re.sub(r"['’`]", '', unidecode(text or '')).lower())


def names_performer(file: str, *names: Optional[str]) -> List[str]:
    """
    The words of the longest of these names of a performer that is in the name of the file, none if none is. Whole words: 'Ann' is not in 'Joanna' or
    'Anna'. ThePornDB tells namesakes apart by a number or a word in brackets, 'Judy 40508': no file has that.
    """
    words = _words(file)
    found: List[str] = []
    for name in names:
        wanted = _words(re.sub(r'\s*\([^)]*\)\s*$|\s+\d{3,}\s*$', '', name or ''))
        if len(''.join(wanted)) < 3 or len(wanted) <= len(found):
            continue
        # or in one: 'EllaHughes'
        if (len(wanted) > 1 and ''.join(wanted) in words) or any(words[start : start + len(wanted)] == wanted for start in range(len(words) - len(wanted) + 1)):
            found = wanted
    return found


def _drop_parts_of_names(scenes: List[Dict]):
    """'Alexa' is no performer of 'Alexa Tomas - Title', if one of the scenes has an Alexa Tomas"""
    performers = [performer for scene in scenes for performer in scene['performers']]
    whole = {tuple(performer['in_file_name']) for performer in performers}
    for performer in performers:
        performer['in_file_name'] = bool(performer['in_file_name']) and not any(set(performer['in_file_name']) < set(name) for name in whole)


def _performers(performers: List[Any], file: str) -> List[Dict]:
    return [
        {
            'name': _get(performer, 'name'),
            'role': _get(performer, 'role'),
            'image': str(_get(performer, 'image') or ''),
            'in_file_name': names_performer(file, _get(performer, 'name'), _get(performer, 'alias')),
        }
        for performer in performers
        if _get(performer, 'name')
    ]


def _with_pictures(performers: List[Dict]) -> List[Dict]:
    """
    Up to three performers that have a picture, those in the name of the file first, then women: they tell scenes apart
    whose cover is the one of the movie
    """
    return sorted((performer for performer in performers if performer['image']), key=lambda performer: (not performer['in_file_name'], performer['role'] != 'Female'))[:PERFORMER_PICTURES]


def candidates(results: Optional[Iterable[Any]], duration: Optional[int], file: str = '', studio: Optional[str] = None) -> List[Dict]:
    """
    The scenes of a log or a search, each once: those with a close phash first, then those with the runtime of the file,
    then by name. The first one is a suggestion if its phash or runtime fits, a similar name alone is none.

    file, studio: the name of the file and the studio namer read from it, to tell the scenes of that studio
    """
    found: List[Dict] = []
    for result in results or []:
        scene = _get(result, 'looked_up')
        scene_id = _get(scene, 'uuid') if scene else None
        if not scene_id:
            continue

        distance, runtime, kind = _get(result, 'phash_distance'), _get(scene, 'duration'), _get(scene, 'type')
        found.append(
            {
                'scene_id': scene_id,
                'type': getattr(kind, 'value', kind),
                'name': _get(scene, 'name'),
                'site': _get(scene, 'site'),
                'same_studio': names_studio(file, _get(scene, 'site'), studio),
                'date': _get(scene, 'date'),
                # the poster is cut out of the background: less to compare with the stills
                'picture_url': _get(scene, 'background_url') or _get(scene, 'poster_url'),
                'performers': _performers(_get(scene, 'performers') or [], file),
                'duration': runtime,
                'difference': int(runtime - duration) if runtime and duration else None,
                'phash_distance': int(distance) if distance is not None else None,
                'name_match': float(_get(result, 'name_match') or 0),
                'suggestion': False,
            }
        )

    _drop_parts_of_names(found)
    for scene in found:
        scene['performer_pictures'] = _with_pictures(scene['performers'])

    found.sort(key=_rank)
    distinct = list({candidate['scene_id']: candidate for candidate in reversed(found)}.values())[::-1]
    if distinct and (_close(distinct[0]) or _same_runtime(distinct[0])):
        distinct[0]['suggestion'] = True

    return distinct


def _close(candidate: Dict) -> bool:
    return candidate['phash_distance'] is not None and candidate['phash_distance'] <= CLOSE_PHASH


def _same_runtime(candidate: Dict) -> bool:
    return candidate['difference'] is not None and abs(candidate['difference']) <= RUNTIME_TOLERANCE


def _rank(candidate: Dict) -> tuple:
    return candidate['phash_distance'] if _close(candidate) else CLOSE_PHASH + 1, not _same_runtime(candidate), -candidate['name_match']


_SORTS = {
    'match': (lambda file: (-file['percentage'], file['name'].lower())),
    'name': (lambda file: file['name'].lower()),
    'date': (lambda file: -file['update_time']),
}


def review_page(config: NamerConfig, listing: FailedList, page: int = 1, per_page: int = 20, sort: str = 'match', query: str = '', show: str = 'all', marks: Optional[Mapping[str, Mapping]] = None, fresh: bool = False) -> Page:
    """
    One page of failed movies.

    marks: what the browser has noted, {file: {'size': bytes, 'choice': 'scene', 'none' or 'delete'}}
    show: 'all', 'open' (without a mark), 'marked' (to be renamed or deleted) or 'none' (none of the scenes fits)
    """
    marks = marks or {}
    files = listing.get(fresh)

    # without a single file the directory is more likely not mounted than emptied: keep the marks
    sizes = {file['file']: file['size'] for file in files}
    dropped = [file for file, mark in marks.items() if sizes.get(file) != mark.get('size') or not _is_there(file, mark.get('size'), config)] if files else []
    if dropped:
        listing.drop([file for file in dropped if not _is_there(file, sizes.get(file), config)])
        files = [file for file in files if file['file'] not in set(dropped) or _is_there(file['file'], file['size'], config)]
    choices = {file: mark.get('choice') for file, mark in marks.items() if file not in dropped}

    if show == 'open':
        files = [file for file in files if file['file'] not in choices]
    elif show == 'marked':
        files = [file for file in files if choices.get(file['file']) in ('scene', 'delete')]
    elif show == 'none':
        files = [file for file in files if choices.get(file['file']) == 'none']

    words = query.lower().split()
    if words:
        files = [file for file in files if all(word in file['file'].lower() for word in words)]

    files.sort(key=_SORTS.get(sort, _SORTS['match']))
    per_page = per_page if per_page in PAGE_SIZES else 20
    while True:
        pages = max(1, -(-len(files) // per_page))
        page = min(max(1, page), pages)
        shown = files[(page - 1) * per_page : page * per_page]
        gone = [file['file'] for file in shown if not _is_there(file['file'], file['size'], config)]
        if not gone:
            return Page([_movie(file, config) for file in shown], len(files), page, pages, dropped)
        # renamed or deleted since they were listed, the next ones move up
        listing.drop(gone)
        files = [file for file in files if file['file'] not in gone]


def studio_of(file: str, config: NamerConfig) -> Optional[str]:
    log = read_failed_log_file(file, config)
    return log.fileinfo.site if log and log.fileinfo else None


def _movie(file: Dict, config: NamerConfig) -> Dict:
    log = read_failed_log_file(file['file'], config)
    hashes = log.fileinfo.hashes if log and log.fileinfo else None
    duration = file['duration'] or (hashes.duration if hashes else None)

    return {**file, 'duration': duration, 'candidates': candidates(log.results if log else None, duration, file['file'], studio_of(file['file'], config))}

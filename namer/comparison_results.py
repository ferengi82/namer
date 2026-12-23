import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path, PurePath
from typing import Dict, List, Optional, Sequence, Set, Tuple, Union

from pathvalidate import Platform, sanitize_filename
from unidecode import unidecode

from namer.configuration import NamerConfig
from namer.fileinfo import FileInfo
from namer.name_formatter import PartialFormatter


# File systems take 255 bytes per name, and a Japanese letter has three of them. The movie's name leaves room for what
# namer puts beside it ('-background.jpeg', '_namer.json.gz').
_MAX_NAME_BYTES = 255
_MAX_STEM_BYTES = _MAX_NAME_BYTES - 16


# Seconds between the runtime of a file and that of its scene: both are rounded, the web ui marks larger differences red
RUNTIME_TOLERANCE = 2


# Bits (of 64) in which the phash of another encoding of a movie may differ, if runtime and title are right as well
NEARLY_EXACT = 8


def _plain(text: Optional[str]) -> str:
    """
    Only letters and digits, 'The Ass Factory' and 'assfactory' are the same studio, 'Analized.com' and 'Analized' too.
    """
    return re.sub(r'^the', '', re.sub(r'[\W_]+', '', re.sub(r'\.(?:com|net)$', '', (text or '').strip(), flags=re.IGNORECASE)).casefold())


def _words(text: Optional[str]) -> Set[str]:
    return set(re.findall(r'[^\W_]+', re.sub(r"['’`]", '', unidecode(text or '')).lower()))


def _has_title(text: Optional[str], title: Optional[str]) -> bool:
    """
    Whether the words of the title are in the text: four of five, at least two, and all of its numbers.
    """
    words = _words(title)
    missing = words - _words(text)
    return len(words - missing) >= 2 and len(missing) <= len(words) / 5 and not any(re.search(r'\d', word) for word in missing)


def _cut(text: str, size: int) -> str:
    data = text.encode('UTF-8')
    return text if len(data) <= size else data[:size].decode('UTF-8', errors='ignore').rstrip(' .-')


def _fit_file_system(name: str, infix_length: int) -> str:
    """
    Shortens the directories and the file of a path that are too long to exist, anything else stays as it is.
    """
    path = PurePath(name)
    stem, suffix = path.stem, path.suffix
    if len(suffix) > 10:  # no extension, but a title with a dot
        stem, suffix = path.name, ''

    parents = [_cut(part, _MAX_NAME_BYTES) for part in path.parent.parts]
    short_stem = _cut(stem, _MAX_STEM_BYTES - infix_length)
    if short_stem == stem and parents == list(path.parent.parts):
        return name

    return str(PurePath(*parents, short_stem + suffix))


@dataclass(init=False, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class Performer:
    """
    Minimal info about a performer, name, and role.
    """

    name: str
    disambiguation: Optional[str]
    alias: Optional[str]
    role: Optional[str]
    image: Optional[Union[Path, str]]
    """
    if available the performers gender, stored as a role.  example: "Female", "Male"
    Useful as many nzbs often don't include the scene name, but instead female performers names,
    or sometimes both.
    Other performers are also used in name matching, if females are attempted first.
    """

    def __init__(self, name, role=None, image=None, alias=None, disambiguation=None):
        self.name = name
        self.disambiguation = disambiguation
        self.alias = alias
        self.role = role
        self.image = image

    def __str__(self):
        name = 'Unknown' if self.name is None else self.name
        if self.disambiguation:
            return name + ' (' + self.disambiguation + ')'

        return name

    def __repr__(self):
        return f'Performer[name={self.name}, role={self.role}, image={self.image}, alias={self.alias}, disambiguation={self.disambiguation}]'


class SceneType(str, Enum):
    SCENE = 'Scene'
    MOVIE = 'Movie'
    JAV = 'JAV'


class HashType(str, Enum):
    PHASH = 'PHASH'
    OSHASH = 'OSHASH'
    MD5 = 'MD5'


@dataclass(init=False, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class SceneHash:
    hash: str
    type: HashType
    duration: Optional[int]

    def __init__(self, scene_hash: str, hash_type: HashType, duration: Optional[int] = None):
        self.hash = scene_hash
        self.type = hash_type
        self.duration = duration


@dataclass(init=False, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class LookedUpFileInfo:
    """
    Information from a call to the porndb about a specific scene.
    """

    # pylint: disable=too-many-instance-attributes

    uuid: Optional[str] = None
    """
    porndb scene id, allowing lookup of more metadata, (tags)
    """

    guid: Optional[str] = None
    """
    porndb guid/stashid
    """

    site: Optional[str] = None
    """
    Site where this video originated, DorcelClub/Deeper/etc.....
    """
    parent: Optional[str] = None
    """
    Middle level studio, like Vixen for Deeper
    """
    network: Optional[str] = None
    """
    Top level studio, like Vixen for Deeper.
    """
    date: Optional[str] = None
    """
    date of initial release, formatted YYYY-mm-dd
    """
    name: Optional[str] = None
    """
    Name of the scene in this video
    """
    description: Optional[str] = None
    """
    Description of the action in this video
    """
    source_url: Optional[str] = None
    """
    Original source location of this video
    """
    poster_url: Optional[str] = None
    """
    Url to download a poster for this video
    """
    performers: List[Performer] = field(default_factory=list)
    """
    List of performers, containing names, and "roles" aka genders, for each performer.
    """
    # genres: List[str] = field(default_factory=list)
    """
    List of genres, per porndb.  Tends to be noisy.
    """
    original_response: Optional[str] = None
    """
    json response parsed in to this object.
    """
    original_query: Optional[str] = None
    """
    url query used to get the above json response
    """
    original_parsed_filename: Optional[FileInfo] = None
    """
    The FileInfo used to build the original_query
    """
    look_up_site_id: Optional[str] = None
    """
    ID Used by the queried site to identify the video
    """
    trailer_url: Optional[str] = None
    """
    The url to download a trailer, should it exist.
    """
    background_url: Optional[str] = None
    """
    The url to download a background image, should it exist.
    """
    tags: List[str] = field(default_factory=list)
    """
    Tags associated with the video.   Noisy and long list.
    """
    hashes: List[SceneHash] = field(default_factory=list)
    """
    Hashes associated with the video.
    """
    type: Optional[SceneType] = None
    """
    movie or scene, a distinction without a difference.
    """
    duration: Optional[int] = None
    """
    Minute long run length of scene or movie.
    """
    resolution: Optional[int] = None
    """
    the width of video in pixels.
    """
    video_codec: Optional[str] = None
    """
    the codec of video.
    """
    audio_codec: Optional[str] = None
    """
    the codec of audio.
    """
    external_id: Optional[str] = None
    """
    Should the source site provide it, the id for the site.
    """
    scene_label: Optional[str] = None
    """
    Who is in the scene and its number, 'Performer [38769]', if other scenes have the same site, date and title: put
    behind the title in the file name.
    """
    is_collected: bool = False
    """
    Indicates if the current user has marked this video as part of their collection.
    """

    def __init__(self):
        self.performers = []
        self.tags = []
        self.hashes = []
        self.original_parsed_filename = FileInfo()

    def label_scene(self):
        """
        Sets scene_label. Women are named if there are any, three at most, and none that the title has already.
        """
        women = [performer.name for performer in self.performers if performer.name and performer.role == 'Female']
        names = women or [performer.name for performer in self.performers if performer.name]
        names = [name for name in names if not _words(name) <= _words(self.name)][:3]
        self.scene_label = ' '.join(filter(None, [', '.join(names), f'[{self.external_id}]' if self.external_id else None])) or None

    def as_dict(self, config: NamerConfig):
        """
        Converts the info in to a dict that can be used
        by PartialFormatter to return a new path for a file.
        """
        if not self.original_parsed_filename:
            self.original_parsed_filename = FileInfo()

        res = self.resolution
        res_str: Optional[str] = None
        if res:
            res_str = '2160p' if res == 2160 else f'{res}p' if res in [1080, 720, 480] else f'{res}'

        vr = ''
        if (self.site and self.site.lower() in config.vr_studios) or any(tag.strip().lower() in config.vr_tags for tag in self.tags):
            vr = 'vr'

        if self.original_query and '/movies' in self.original_query and (self.site and self.site.lower().replace(' ', '') not in config.movie_data_preferred):
            self.type = SceneType.MOVIE
        elif self.original_query and '/jav' in self.original_query:
            self.type = SceneType.JAV
        else:
            self.type = SceneType.SCENE

        return {
            'uuid': self.uuid,
            'date': self.date,
            'year': self.date[0:4] if self.date else None,
            'description': self.description,
            'name': f'{self.name} - {self.scene_label}' if self.name and self.scene_label else self.name,
            'site': self.site.replace(' ', '') if self.site else None,
            'full_site': self.site,
            'parent': self.parent.replace(' ', '') if self.parent else None,
            'full_parent': self.parent,
            'network': self.network.replace(' ', '') if self.network else None,
            'full_network': self.network,
            'performers': ', '.join(map(lambda p: p.name, filter(lambda p: p.role == 'Female', self.performers))) if self.performers else None,
            'all_performers': ', '.join(map(lambda p: p.name, self.performers)) if self.performers else None,
            'performer-sites': ', '.join(map(lambda p: p.alias, filter(lambda p: p.role == 'Female' and p.alias, self.performers))) if self.performers else None,
            'all_performer-sites': ', '.join(map(lambda p: p.alias, filter(lambda p: p.alias, self.performers))) if self.performers else None,
            'ext': self.original_parsed_filename.extension if self.original_parsed_filename else None,
            'source_file_name': self.original_parsed_filename.source_file_name if self.original_parsed_filename else None,
            'source_file_stem': self.original_parsed_filename.source_file_stem if self.original_parsed_filename else None,
            'trans': self.original_parsed_filename.trans if self.original_parsed_filename else None,
            'vr': vr,
            'resolution': res_str,
            'video_codec': self.video_codec,
            'audio_codec': self.audio_codec,
            'type': self.type.value,
            'external_id': self.external_id,
        }

    def new_file_name(self, template: str, config: NamerConfig, infix: str = '(0)') -> str:
        """
        Constructs a new file name based on a template (describe in NamerConfig)
        """
        dictionary = self.as_dict(config)
        clean_dic = self.__cleanup_dictionary(dictionary)
        fmt = PartialFormatter(missing='', bad_fmt='---')

        name = fmt.format(template, **clean_dic)
        if name.startswith('/'):
            name = '.' + name

        name = _fit_file_system(name, len(infix))

        if infix != '(0)':
            # will apply the infix before the file extension if just a file name, if a path, with apply
            # the infix after the fist part (first directory name) of the (sub)path
            path = PurePath(name)
            name = path.stem + infix + path.suffix
            if path.parts:
                name = str(path.parent / name)

        if config.plex_hack:
            name = re.sub(r'[sS]\d{1,3}:?[eE]\d{1,3}', '', name)

        if config.path_cleanup:
            path = PurePath(name)
            name = path.stem
            name = re.sub(r'[- ]+$', '', name)
            name = re.sub(r'-\s+-', '-', name)
            name = name + path.suffix
            if path.parts:
                name = str(path.parent / name)

        return name

    @staticmethod
    def __cleanup_dictionary(dictionary: Dict[str, Optional[str]]) -> Dict[str, str]:
        clean_dic = {}
        for key, value in dictionary.items():
            value = str(value) if value else ''

            if key != 'uuid':
                value = value.replace('/', ' ').replace('\\', ' ')

            value = sanitize_filename(value, platform=Platform.UNIVERSAL.value)
            clean_dic[key] = str(value)

        return clean_dic

    def found_via_phash(self) -> bool:
        return bool(self.original_query and '?hash=' in self.original_query)


@dataclass(init=True, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class ComparisonResult:
    """
    Represents the comparison from a FileInfo and a LookedUpFileInfo, it will be
    considered a match if the creation dates match, the studio matches, and the original
    scene/perform part of a file name can match any combination of the metadata about
    actor names and/or scene name.   RapidFuzz is used to make the comparison.
    """

    name: str
    name_match: float
    """
    How closely did the name found in FileInfo match (via RapidFuzz string comparison)
    The performers and scene name found in LookedUpFileInfo.  Various combinations of performers
    and scene namer are used for attempted matching.
    """

    site_match: bool
    """
    Did the studios match between filenameparts and looked up
    """

    date_match: bool
    """
    Did the dates match between filenameparts and looked up
    """

    name_parts: Optional[FileInfo]
    """
    Parts of the file name that were parsed and used as search parameters.
    """

    looked_up: LookedUpFileInfo
    """
    Info pulled from the porndb.  When doing searches it will not include tags, only included when
    performing a lookup by id (which is done only after a match is made.)
    """

    phash_distance: Optional[int]
    """
    How close searched hash to database one.
    """

    phash_duration: Optional[bool]
    """
    Duration diff with phash duration.
    """

    def is_phash_match(self, target_distance: int = 0) -> bool:
        """
        Returns true if match is a phash match.
        """
        return self.phash_distance is not None and self.phash_distance <= target_distance and self.phash_duration is not None

    def is_name_match(self, target: float = 94.9) -> bool:
        """
        Returns true if site, date and name are those of the file name.
        """
        return bool(self.site_match and self.date_match and self.name_match and self.name_match >= target)

    def is_match(self, target: float = 94.9, target_distance: int = 0) -> bool:
        """
        Returns true if site and creation data match exactly, and if the name fuzzes against
        the metadate to 90% or more (via RapidFuzz, and various concatenations of metadata about
        actors and scene name) or is a phash match.
        """
        return self.is_name_match(target) or self.is_phash_match(target_distance)

    def is_super_match(self, target: float = 94.9, target_distance: int = 0) -> bool:
        """
        Returns true if site and creation data match exactly, and if the name fuzzes against
        the metadate to 95% or more (via RapidFuzz, and various concatenations of metadata about
        actors and scene name) and is a phash match.
        """
        return self.is_name_match(target) and self.is_phash_match(target_distance)

    def as_dict(self) -> dict:
        return {
            'name': self.name,
            'name_match': self.name_match,
            'site_match': self.site_match,
            'date_match': self.date_match,
            'phash_distance': self.phash_distance,
            'phash_duration': self.phash_duration,
        }


@dataclass(init=True, repr=False, eq=True, order=False, unsafe_hash=True, frozen=False)
class ComparisonResults:
    results: List[ComparisonResult]
    fileinfo: Optional[FileInfo]
    preferred_studios: Sequence[str] = ()
    """
    Where to look first for a scene that several studios have, the most important one first.
    """

    def get_match(self) -> Optional[ComparisonResult]:
        results = self.__without_wrong_phashes()
        matches = [result for result in results if result.is_match()]
        if not matches:
            return self.__as_the_file_name_says(results) or self.__nearly_exact(results)

        kept, fitting = self.__one_entry_per_scene(matches)
        dropped = {id(result) for result in matches} - {id(result) for result in kept}
        return self.__decide([result for result in results if id(result) not in dropped], fitting)

    def __without_wrong_phashes(self) -> List[ComparisonResult]:
        """
        Anyone can send a phash to ThePornDB, to the wrong scene as well: the phash alone does not do if the entry has clearly
        another runtime than the file and its title is not in the file name either. Unless another studio has that scene too.
        """
        duration = self.fileinfo.hashes.duration if self.fileinfo and self.fileinfo.hashes else None

        def wrong(result: ComparisonResult) -> bool:
            other = result.looked_up.duration
            if not duration or not other or not result.is_phash_match() or result.is_name_match():
                return False

            return abs(other - duration) > max(60, max(other, duration) / 10) and not _has_title(self.fileinfo.source_file_stem, result.looked_up.name)

        suspects = [result for result in self.results or [] if wrong(result)]
        titles = {_plain(result.looked_up.name) for result in self.results or [] if result.is_phash_match() and all(result is not suspect for suspect in suspects)} - {''}
        dropped = {id(result) for result in suspects if _plain(result.looked_up.name) not in titles}
        return [result for result in self.results or [] if id(result) not in dropped]

    def __fits(self, result: ComparisonResult) -> bool:
        duration = self.fileinfo.hashes.duration if self.fileinfo and self.fileinfo.hashes else None
        return bool(duration and result.looked_up.duration and abs(result.looked_up.duration - duration) <= RUNTIME_TOLERANCE)

    def __one_scene(self, entries: List[ComparisonResult], distance: int) -> bool:
        """
        Whether entries of one title are one scene, not the parts of a movie: ThePornDB has those with one title and date as
        well, most without a runtime. The phash tells, or the runtime of all of them.
        """
        if all(result.is_phash_match(distance) for result in entries):
            return True

        dates = {result.looked_up.date for result in entries}
        known = bool(self.fileinfo and self.fileinfo.hashes and self.fileinfo.hashes.duration)
        return len(dates) == 1 and all(dates) and self.__same_runtime(entries) and (not known or any(self.__fits(result) for result in entries))

    @staticmethod
    def __same_runtime(entries: List[ComparisonResult], none: bool = False) -> bool:
        durations = [result.looked_up.duration or 0 for result in entries]
        return min(durations) > 0 and max(durations) - min(durations) <= RUNTIME_TOLERANCE if durations else none

    def __one_entry_per_scene(self, matches: List[ComparisonResult], distance: int = 0) -> Tuple[List[ComparisonResult], List[ComparisonResult]]:
        """
        ThePornDB has some scenes several times. Of those at several studios the one of the most preferred studio is kept,
        of those entered twice by one studio (same title, date and runtime) any. Returns them, and those of them that have
        the runtime of the file, here or at one of the studios left out.
        """
        ranks = {_plain(studio): rank for rank, studio in reversed(list(enumerate(self.preferred_studios)))}
        scenes: Dict[Tuple, List[ComparisonResult]] = {}
        for number, result in enumerate(matches):
            title = _plain(result.looked_up.name)
            scenes.setdefault((title, result.looked_up.type) if title else (number,), []).append(result)

        chosen: List[ComparisonResult] = []
        fitting: List[ComparisonResult] = []
        for entries in scenes.values():
            kept = entries
            if self.__one_scene(entries, distance):
                best = min(ranks.get(_plain(result.looked_up.site), len(ranks)) for result in entries)
                kept = [result for result in entries if ranks.get(_plain(result.looked_up.site), len(ranks)) == best]

            twins: Dict[Tuple, List[ComparisonResult]] = {}
            for number, result in enumerate(kept):
                site, date = _plain(result.looked_up.site), result.looked_up.date
                twins.setdefault((site, date) if site and date else (number,), []).append(result)

            kept = []
            for same in twins.values():
                if len(same) > 1 and self.__one_scene(same, distance) and self.__same_runtime([result for result in same if result.looked_up.duration], True):
                    same = [min(same, key=lambda result: (not result.is_phash_match(distance), not self.__fits(result), not result.looked_up.duration, str(result.looked_up.uuid)))]
                kept += same

            chosen += kept
            fitting += [result for result in kept if self.__fits(result)] or (kept if any(self.__fits(result) for result in entries) else [])

        return chosen, fitting

    def __nearly_exact(self, results: List[ComparisonResult]) -> Optional[ComparisonResult]:
        """
        Another encoding of a scene has a slightly different phash. It is the only scene with one so similar and with the
        runtime of the file, and its title is in the file name.
        """
        similar = [result for result in results if result.is_phash_match(NEARLY_EXACT)]
        kept, _ = self.__one_entry_per_scene([result for result in similar if self.__fits(result) or not result.looked_up.duration], NEARLY_EXACT)
        if len(kept) != 1 or not self.__fits(kept[0]):
            return None

        return kept[0] if _has_title(self.fileinfo.source_file_stem, kept[0].looked_up.name) else None

    def __as_the_file_name_says(self, results: List[ComparisonResult]) -> Optional[ComparisonResult]:
        """
        Site, date, title and runtime of the file are those of one entry only. The phash may be at the entry of another site
        for the same scene (one of a preferred studio is taken then), but not at a scene of another title.
        """
        info = self.fileinfo
        if not info or not info.site or not info.date:
            return None

        titled = [result for result in results if result.site_match and result.date_match and _has_title(info.source_file_stem, result.looked_up.name)]
        named = [result for result in titled if self.__fits(result)]
        kept = named
        if len(named) == len(titled) or all(result.is_phash_match() for result in named):
            # otherwise there are several parts, two of them may well have the same runtime
            kept, _ = self.__one_entry_per_scene(named)
        if len(kept) != 1:
            return None

        distance = 0 if any(result.is_match() for result in results) else NEARLY_EXACT
        others = [result for result in results if result.is_phash_match(distance) and all(result is not entry for entry in named)]
        same = [result for result in others if _has_title(result.looked_up.name, kept[0].looked_up.name)]
        if any(self.__fits(result) for result in others if all(result is not entry for entry in same)) or (others and not same):
            return None

        studios = [_plain(studio) for studio in self.preferred_studios]
        for studio in studios:
            preferred = [result for result in kept + same if _plain(result.looked_up.site) == studio]
            if preferred:
                return preferred[0] if len(preferred) == 1 else None

        return kept[0]

    def __decide(self, results: List[ComparisonResult], fitting: List[ComparisonResult]) -> Optional[ComparisonResult]:
        match = None
        if results[0].is_match():
            # verify the match isn't covering over a better namer match, if it is, no match shall be made
            # implying that the site and date on the name of the file may be wrong.   leave it for the user
            # to sort it out.
            match: Optional[ComparisonResult] = results[0]
            for potential in results[1:]:
                # Now that matches are unique in the list, don't match if there are multiple
                if match:
                    if not match.is_super_match() and potential.is_match() or potential.is_super_match():  # noqa: SIM114
                        match = None
                    elif not match.is_super_match() and not match.is_phash_match() and potential.name_match > match.name_match:
                        match = None

        matches = [result for result in results if result.is_match()]
        return match or self.__same_scene_on_several_sites(matches) or self.__named_by_the_file(matches) or self.__of_the_same_runtime(matches, fitting) or self.__as_the_file_name_says(results) or self.__named_anywhere(matches)

    @staticmethod
    def __same_scene_on_several_sites(matches: List[ComparisonResult]) -> Optional[ComparisonResult]:
        """
        ThePornDB lists some scenes under several sites, each with the exact phash of the file. When they are one scene
        (title, date and type), and the file name names exactly one of these sites, that one is meant.
        """
        scenes = {(re.sub(r'[\W_]+', '', result.looked_up.name or '').casefold(), result.looked_up.date, result.looked_up.type) for result in matches}
        if len(scenes) != 1 or not all(scenes.pop()) or not all(result.is_phash_match() for result in matches):
            return None

        named = [result for result in matches if result.site_match]
        return named[0] if len(named) == 1 else None

    @staticmethod
    def __named_by_the_file(matches: List[ComparisonResult]) -> Optional[ComparisonResult]:
        """
        ThePornDB lists the phash of some movies under an unrelated scene as well. Of several exact phash matches, the one
        whose site and title are in the file name is meant, if the others are far from it: no similar title, or not of the
        date in the file name. Nothing is decided when site and date of the file name are those of another match.
        """
        named = [result for result in matches if result.site_match and (result.name_match or 0) >= 89.9]
        dated = [result for result in matches if result.site_match and result.date_match]
        if not all(result.is_phash_match() for result in matches):
            return None

        if len(dated) == 1 and dated[0] in named:
            return dated[0]

        if len(named) == 1 and not dated and all((result.name_match or 0) < 70 for result in matches if result is not named[0]):
            return named[0]

        return None

    def __named_anywhere(self, matches: List[ComparisonResult]) -> Optional[ComparisonResult]:
        """
        The parts of a file name are not always read right ('vrconk..Performer.-..Title..01.07.19..Oculus.6k'). Of several
        exact phash matches the only one whose site and title are anywhere in it is meant, if it has the runtime of the
        file, and the titles of the others are far from the file name.
        """
        stem = self.fileinfo.source_file_stem if self.fileinfo else None
        if not stem or len(matches) < 2 or not all(result.is_phash_match() for result in matches):
            return None

        def has_site(result: ComparisonResult) -> bool:
            site = _plain(result.looked_up.site)
            return len(site) >= 4 and site in _plain(stem)

        named = [result for result in matches if has_site(result) and _has_title(stem, result.looked_up.name)]
        if len(named) != 1 or not self.__fits(named[0]):
            return None

        for result in matches:
            words = _words(result.looked_up.name)
            if result is not named[0] and (not words or len(words & _words(stem)) * 2 >= len(words) or (result.site_match and result.date_match)):
                return None

        return named[0]

    def __of_the_same_runtime(self, matches: List[ComparisonResult], fitting: List[ComparisonResult]) -> Optional[ComparisonResult]:
        """
        Of several matches, the only one with the runtime of the file is meant. Nothing is decided when the file name has
        the site, date and title of another one only.
        """
        if len(matches) < 2 or len(fitting) != 1:
            return None

        named = [result for result in matches if result.is_name_match()]
        if not named or fitting[0] in named or (not self.fileinfo.site and fitting[0].date_match):
            return fitting[0]

        return None

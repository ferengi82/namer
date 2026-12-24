"""
Adds finished movies to a Stash server and fills them with the data of ThePornDB.

Stash works its jobs off one after the other, so a scan may start hours later. Processing never waits for it: finished
movies are noted in a file, which survives a restart, and a thread of the watchdog follows them up.
"""

import contextlib
import json
import os
import time
from pathlib import Path
from threading import Event, RLock
from typing import Any, Callable, Dict, List, Optional

import requests
from loguru import logger

from namer.command import is_relative_to
from namer.comparison_results import LookedUpFileInfo
from namer.configuration import NamerConfig

POLL_SECONDS = 30
MAX_SCANS = 3
MAX_TRIES = 48  # with at most an hour between them: about two days
WATCH_SECONDS = 24 * 3600  # a movie renamed within that time after it was added is scanned again, Stash then follows it
_LOCK = RLock()

SCAN_OPTIONS = ('rescan', 'scanGenerateCovers', 'scanGeneratePreviews', 'scanGenerateImagePreviews', 'scanGenerateSprites', 'scanGeneratePhashes', 'scanGenerateImagePhashes', 'scanGenerateThumbnails', 'scanGenerateClipPreviews')

FIND_SCENE = """query($path: String!) { findScenes(scene_filter: {path: {value: $path, modifier: EQUALS}}, filter: {per_page: 25}) {
    scenes { id files { path } stash_ids { endpoint stash_id } tags { id } performers { id } } } }"""
SCRAPE = """query($source: ScraperSourceInput!, $input: ScrapeSingleSceneInput!) { scrapeSingleScene(source: $source, input: $input) {
    title code details director date urls image remote_site_id
    studio { stored_id name urls image remote_site_id parent { stored_id name urls image remote_site_id } }
    performers { stored_id name disambiguation gender urls birthdate death_date ethnicity country eye_color hair_color height weight measurements
        fake_tits career_start career_end tattoos piercings aliases images details remote_site_id }
    tags { stored_id name remote_site_id } } }"""


class StashError(Exception):
    """Stash refused a request; another one may work"""


class Stash:
    def __init__(self, config: NamerConfig):
        url = config.stash_url.strip().rstrip('/')
        self.url = url if url.endswith('/graphql') else url + '/graphql'
        self.endpoint = config.stash_tpdb_endpoint
        self.headers = {'ApiKey': config.stash_api_key} if config.stash_api_key else {}

    def ask(self, query: str, **variables) -> Dict[str, Any]:
        response = requests.post(self.url, json={'query': query, 'variables': variables}, headers=self.headers, timeout=(10, 120))
        try:
            answer = response.json()
        except ValueError:
            answer = {}
        if not isinstance(answer, dict):
            answer = {}
        if answer.get('errors'):
            raise StashError('; '.join(str(error.get('message')) for error in answer['errors']))
        if not response.ok or not answer.get('data'):
            raise StashError(f'HTTP {response.status_code}')
        return answer['data']

    def scan(self, paths: List[str]) -> str:
        """Starts a scan of these files with the options set in Stash, returns the id of the job"""
        options = self.ask('{ configuration { defaults { scan { %s } } } }' % ' '.join(SCAN_OPTIONS))['configuration']['defaults']['scan']
        options = options or {'scanGenerateCovers': True}
        options = {**{key: value for key, value in options.items() if value is not None}, 'scanGeneratePhashes': True}
        return str(self.ask('mutation($input: ScanMetadataInput!) { metadataScan(input: $input) }', input={'paths': paths, **options})['metadataScan'])

    def is_working_on(self, job: str) -> bool:
        found = self.ask('query($id: ID!) { findJob(input: {id: $id}) { status } }', id=job)['findJob']
        return found is not None and found['status'] in ('READY', 'RUNNING', 'STOPPING')

    def find(self, path: str) -> Optional[dict]:
        # % and _ may count as placeholders there
        return next((scene for scene in self.ask(FIND_SCENE, path=path)['findScenes']['scenes'] if path in [file['path'] for file in scene['files']]), None)

    def lookup(self, scene_id: str, guid: Optional[str]) -> Optional[dict]:
        """The scene namer assigned, or without one the only scene that has the fingerprints of the file"""
        search = {'query': guid} if guid else {'scene_id': scene_id}
        found = self.ask(SCRAPE, source={'stash_box_endpoint': self.endpoint}, input=search)['scrapeSingleScene'] or []
        if guid:
            found = [scene for scene in found if scene.get('remote_site_id') == guid]
        return found[0] if len(found) == 1 else None

    def update(self, scene: dict, data: dict):
        known = [entry for entry in scene['stash_ids'] if entry['endpoint'] == self.endpoint]
        other_scene = any(entry['stash_id'] != data['remote_site_id'] for entry in known)

        def with_present(kind: str, found: List[Optional[str]]) -> List[str]:
            present = [] if other_scene else [entry['id'] for entry in scene[kind]]
            return list(dict.fromkeys(present + [entry for entry in found if entry]))

        values = {key: data.get(key) for key in ('title', 'code', 'details', 'director', 'date', 'urls')}
        values['cover_image'] = data.get('image')
        values['studio_id'] = self.__studio(data.get('studio'))
        values = {key: value for key, value in values.items() if value}
        values['performer_ids'] = with_present('performers', [self.__performer(entry) for entry in data.get('performers') or []])
        values['tag_ids'] = with_present('tags', [self.__stored('tag', entry, {}) for entry in data.get('tags') or []])
        values['stash_ids'] = [{'endpoint': entry['endpoint'], 'stash_id': entry['stash_id']} for entry in scene['stash_ids'] if entry['endpoint'] != self.endpoint] + self.__ids(data)
        self.ask('mutation($input: SceneUpdateInput!) { sceneUpdate(input: $input) { id } }', input={'id': scene['id'], **values})

    def __ids(self, entry: dict) -> List[dict]:
        return [{'endpoint': self.endpoint, 'stash_id': entry['remote_site_id']}] if entry.get('remote_site_id') else []

    def __studio(self, studio: Optional[dict]) -> Optional[str]:
        if not studio:
            return None
        if studio.get('stored_id'):
            return studio['stored_id']
        return self.__stored('studio', studio, {'urls': studio.get('urls'), 'image': studio.get('image'), 'parent_id': self.__studio(studio.get('parent'))})

    def __performer(self, performer: dict) -> Optional[str]:
        if performer.get('stored_id'):
            return performer['stored_id']
        same = ('disambiguation', 'gender', 'urls', 'birthdate', 'death_date', 'ethnicity', 'country', 'eye_color', 'hair_color', 'measurements', 'fake_tits', 'career_start', 'career_end', 'tattoos', 'piercings', 'details')
        values = {key: performer.get(key) for key in same}
        for key, name in (('height', 'height_cm'), ('weight', 'weight')):
            if str(performer.get(key) or '').isdigit():
                values[name] = int(performer[key])
        aliases = {alias.strip() for alias in (performer.get('aliases') or '').split(',')}
        values['alias_list'] = sorted(aliases - {'', performer['name']})
        values['image'] = next(iter(performer.get('images') or []), None)
        return self.__stored('performer', performer, values)

    def __stored(self, kind: str, entry: dict, values: dict) -> Optional[str]:
        """The id of a studio, performer or tag in Stash, created if it is missing. None if that is not possible."""
        if entry.get('stored_id'):
            return entry['stored_id']

        create = f'mutation($input: {kind.capitalize()}CreateInput!) {{ {kind}Create(input: $input) {{ id }} }}'
        least = {'name': entry['name'], 'stash_ids': self.__ids(entry)}
        error: Optional[StashError] = None
        # Stash checks what ThePornDB says about a performer, one odd value must not cost the performer
        for more in ({key: value for key, value in values.items() if value}, {key: values[key] for key in ('parent_id', 'disambiguation') if values.get(key)}):
            try:
                return self.ask(create, input={**least, **more})[f'{kind}Create']['id']
            except StashError as refused:
                error = refused

        # most likely there is one of that name already
        plural = f'{kind}s'
        find = f'query($name: String!) {{ find{plural.capitalize()}({kind}_filter: {{name: {{value: $name, modifier: EQUALS}}}}) {{ {plural} {{ id stash_ids {{ endpoint }} }} }} }}'
        found = [item for item in self.ask(find, name=entry['name'])[f'find{plural.capitalize()}'][plural] if self.endpoint not in [known['endpoint'] for known in item['stash_ids']]]
        if len(found) == 1:
            return found[0]['id']
        logger.warning('Stash: {} "{}" could not be created, left out: {}', kind, entry['name'], error)
        return None


def _file(config: NamerConfig) -> Path:
    return Path(config.database_path) / 'namer_stash.json'


def _read(config: NamerConfig) -> List[dict]:
    try:
        entries = json.loads(_file(config).read_text(encoding='UTF-8'))
    except FileNotFoundError:
        return []
    except ValueError as error:
        logger.error('{} is not readable, starting anew: {}', _file(config), error)
        return []
    return [entry for entry in entries if isinstance(entry, dict) and entry.get('path')] if isinstance(entries, list) else []


def _change(config: NamerConfig, change: Callable[[List[dict]], List[dict]]):
    with _LOCK:
        file = _file(config)
        file.parent.mkdir(parents=True, exist_ok=True)
        part = file.with_name(file.name + '.part')
        part.write_text(json.dumps(change(_read(config)), indent=1), encoding='UTF-8')
        os.replace(part, file)


def _save(config: NamerConfig, entry: dict, done: bool = False):
    """Writes back what became of entry, unless the same path was finished anew meanwhile"""

    def change(entries: List[dict]) -> List[dict]:
        same = [other['path'] == entry['path'] and other.get('added') == entry.get('added') for other in entries]
        return [entry if is_it else other for other, is_it in zip(entries, same) if not (is_it and done)]

    _change(config, change)


def _state(file: Path) -> List[int]:
    stat = file.stat()
    return [stat.st_size, stat.st_mtime_ns]


def _renamed(entry: dict) -> Optional[Path]:
    """The file of entry under a new name in the same directory: other programs may rename it before Stash scans it"""
    if not entry.get('state'):
        return None
    path, found = Path(entry['path']), []
    if path.parent.is_dir():
        for file in path.parent.iterdir():
            with contextlib.suppress(OSError):  # taken away meanwhile
                if file.suffix.lower() == path.suffix.lower() and _state(file) == entry['state'] and file.is_file():
                    found.append(file)
    return found[0] if len(found) == 1 else None


def add_to_stash(video_file: Path, metadata: Optional[LookedUpFileInfo], config: NamerConfig):
    """Notes a finished movie for Stash. A failure here never harms the movie."""
    if not config.stash_enabled or not config.stash_url:
        return
    if config.stash_dirs and not any(is_relative_to(video_file, directory) for directory in config.stash_dirs):
        logger.debug('Stash: {} is in none of the stash_dirs, not added', video_file)
        return

    # the stash-box of ThePornDB only knows scenes by their id
    guid = metadata.guid if metadata and (metadata.uuid or '').startswith(('scenes/', 'jav/', 'javs/')) else None
    entry = {'path': str(video_file), 'guid': guid, 'added': time.time()}
    try:
        entry['state'] = _state(video_file)
        _change(config, lambda entries: [other for other in entries if other['path'] != entry['path']] + [entry])
    except OSError as error:
        logger.error('Stash: could not note {}: {}', video_file, error)


def follow_up(config: NamerConfig):
    """One round: scans what is new, fills in what Stash has scanned"""
    now = time.time()
    with _LOCK:
        entries = _read(config)
    entries = [entry for entry in entries if entry.get('next', 0) <= now]
    if not entries:
        return

    stash = Stash(config)
    working: Dict[str, bool] = {}
    to_scan = []
    for entry in entries:
        path = entry['path']
        if not Path(path).is_file():
            renamed = _renamed(entry)
            _save(config, entry, done=True)
            if renamed is None:
                logger.log('INFO' if entry.get('filled') else 'WARNING', 'Stash: {} is gone{}', path, '' if entry.get('filled') else ', not added')
                continue
            logger.info('Stash: {} is now {}', path, renamed.name)
            path = str(renamed)
            entry = {**{key: entry.get(key) for key in ('guid', 'added', 'state')}, 'path': path}
            _change(config, lambda others, new=entry: [other for other in others if other['path'] != new['path']] + [new])

        if entry.get('filled'):
            if now - entry['filled'] > WATCH_SECONDS:
                _save(config, entry, done=True)
            continue

        try:
            job = entry.get('job')
            if job is None:
                to_scan.append(entry)
                continue
            if job not in working:
                working[job] = stash.is_working_on(job)
            if working[job]:
                continue

            scene = stash.find(path)
            if scene is None:
                if entry.get('scans', 0) >= MAX_SCANS:
                    logger.error('Stash did not add {}: is its directory one of the libraries of Stash?', path)
                    _save(config, entry, done=True)
                else:
                    to_scan.append(entry)
                continue

            _fill_in(stash, scene, entry)
            _save(config, {**entry, 'filled': time.time()})
        except StashError as error:
            tries = entry['tries'] = entry.get('tries', 0) + 1
            if tries >= MAX_TRIES:
                logger.error('Stash: giving up on {}: {}', path, error)
            else:
                logger.warning('Stash: {} failed, trying again later: {}', path, error)
                entry['next'] = time.time() + min(60 * 2 ** (tries - 1), 3600)
            _save(config, entry, done=tries >= MAX_TRIES)

    if to_scan:
        job = stash.scan([entry['path'] for entry in to_scan])
        for entry in to_scan:
            _save(config, {**entry, 'job': job, 'scans': entry.get('scans', 0) + 1})
        logger.info('Stash: scan of {} file(s) requested', len(to_scan))


def _fill_in(stash: Stash, scene: dict, entry: dict):
    path, guid = entry['path'], entry.get('guid')
    if guid and {'endpoint': stash.endpoint, 'stash_id': guid} in scene['stash_ids']:
        logger.info('Stash: {} has the data of its scene already', path)
        return

    data = stash.lookup(scene['id'], guid)
    if data is None:
        logger.warning('Stash: {} was added, but ThePornDB gave no data for it', path)
        return

    stash.update(scene, data)
    logger.success('Stash: added {} as scene {}', path, scene['id'])


def run(config: NamerConfig, stopping: Event):
    """Follows up until namer stops"""
    unreachable = False
    while not stopping.wait(POLL_SECONDS):
        try:
            follow_up(config)
            unreachable = False
        except (requests.RequestException, StashError, OSError) as error:
            # an outage is said once, not every 30 s
            if not unreachable:
                logger.warning('Stash at {} does not answer, trying on: {}', config.stash_url, error)
            unreachable = True
        except Exception as error:  # the thread has to go on
            logger.exception('Stash: {}', error)

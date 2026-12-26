"""
A file watching service to rename movie files and move them
to relevant locations after match the file against the theporndb.
"""

import contextlib
import os
import re
import signal
import sys
import tempfile
import threading
import time
from bisect import bisect_right
from contextlib import suppress
from pathlib import Path
from platform import system
from queue import Queue
from threading import Event, RLock, Thread
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

import schedule
from loguru import logger
from watchdog.events import FileAttribEvent, FileModifiedEvent, FileSystemEvent, FileSystemMovedEvent, PatternMatchingEventHandler
from watchdog.observers.api import BaseObserver
from watchdog.observers.polling import PollingEmitter
from watchdog.utils.dirsnapshot import DirectorySnapshot

from namer import stash
from namer.command import Command, free_path, gather_target_files_from_dir, is_interesting_movie, is_movie_of_ignored_format, is_nameless, is_pack, is_relative_to, make_command_relative_to, move_command_files, move_file
from namer.configuration import NamerConfig
from namer.configuration_utils import verify_configuration
from namer.metadataapi import get_user_info
from namer.name_formatter import PartialFormatter
from namer.namer import process_file
from namer.unfinished import PART_SUFFIX, forget, keep_journal
from namer.web.actions import warm_up_failed_files
from namer.web.logs import recent_log
from namer.web.server import NamerWebServer


def __is_file_in_use_windows(file: Path):
    try:
        file.rename(file)
    except PermissionError:
        return True
    else:
        return False


def __is_file_in_use_unix(file: Path):
    try:
        # pylint: disable=consider-using-with
        buffered_reader = open(file, mode='rb')  # noqa: SIM115
        buffered_reader.close()
    except PermissionError:
        return True
    else:
        return False


def is_file_in_use(file: Optional[Path]):
    if not file or not file.exists():
        return False

    if system() == 'Windows':
        return __is_file_in_use_windows(file)
    else:
        return __is_file_in_use_unix(file)


# A file changed within so many seconds may still be written. Opening it (is_file_in_use) does not tell on
# Linux: a file being copied opens fine, and it was moved away half written.
QUIET_SECONDS = 10
COPY_CHECK_SECONDS = 2

# set when namer is asked to stop: a file still being copied in is left for the next start
STOPPING = Event()


def done_copying(file: Optional[Path]) -> bool:
    """
    Waits while a file is still being written: until it is no longer in use and neither its size nor its time of
    change moved within QUIET_SECONDS. A file left alone that long counts at once, so a startup over thousands of
    files does not wait for each of them. False if the file is gone.
    """
    if not file or not file.exists() or STOPPING.is_set():
        return False

    while is_file_in_use(file):
        if STOPPING.is_set():
            return False
        time.sleep(COPY_CHECK_SECONDS)

    try:
        last = file.stat()
        unchanged_since = time.monotonic()
        # the time of change may lie in the future (kept by a download, clock of a NAS): then only the time it was seen
        # unchanged tells, waiting for its age to pass blocked all files after it
        while time.time() - last.st_mtime < QUIET_SECONDS and time.monotonic() - unchanged_since < QUIET_SECONDS:
            if STOPPING.is_set():
                return False
            time.sleep(COPY_CHECK_SECONDS)
            current = file.stat()
            if (current.st_size, current.st_mtime) != (last.st_size, last.st_mtime):
                last = current
                unchanged_since = time.monotonic()
    except FileNotFoundError:
        return False

    return True


def handle(command: Command):
    """
    Responsible for processing and moving new movie files. A file whose processing raised stays no longer in the
    work dir until the next restart (videoconvert took that for a stalled namer): it goes to the failed dir, from where
    it is retried with the others.
    """
    try:
        process_file(command)
    except Exception:
        logger.exception('Processing failed: {}', command.input_file)
        try:
            config = command.config
            if command.input_file.exists() and is_relative_to(command.input_file, config.work_dir):
                failed = move_command_files(command, config.failed_dir)
                if failed:
                    logger.warning('Moved to the failed dir after the error: {}', failed.input_file)
        except Exception:
            logger.exception('Could not move {} to the failed dir', command.input_file)


class CommandQueue(Queue):
    """
    New movies before those of a retry: thousands of them, at some ten rate limited requests each, take hours.
    Those of a retry by name: movies of one site share some searches, and the cache keeps the answers for a few minutes
    only (some 14% fewer requests for 6,000 movies).
    """

    def _init(self, maxsize: int):
        super()._init(maxsize)
        self.__targets: Dict[int, str] = {}

    def holds(self, command: Command) -> bool:
        """
        Whether the movie is waiting already. The paths were looked up when they were queued: to do so for all of them
        with each new one kept namer busy for 40 minutes when 9,700 movies were retried.
        """
        target = command.get_command_target()
        with self.mutex:
            return target in self.__targets.values()

    def _get(self) -> Optional[Command]:
        item = super()._get()
        self.__targets.pop(id(item), None)
        return item

    def _put(self, item: Optional[Command]):
        if getattr(item, 'target_movie_file', None):
            self.__targets[id(item)] = item.get_command_target()

        if item is None:
            self.queue.append(item)
            return

        position = next((position for position, queued in enumerate(self.queue) if queued is None or queued.retried), len(self.queue))
        if item.retried:
            end = len(self.queue) - (1 if self.queue and self.queue[-1] is None else 0)
            position = bisect_right(self.queue, self.__name_of(item), position, end, key=self.__name_of)
        self.queue.insert(position, item)

    @staticmethod
    def __name_of(command: Command) -> str:
        return command.input_file.name.casefold()


# what the retry moved to the watch dir, until it is taken up there
_RETRIED: Set[Path] = set()


@logger.catch  # an error in a scheduled job would end namer
def retry_failed(namer_config: NamerConfig):
    """
    Moves the contents from the failed dir to the watch dir to attempt reprocessing.
    """
    logger.info('Retry failed items:')

    # remove all old namer log files
    for log_file in list(namer_config.failed_dir.rglob('**/*_namer.json.gz')):
        log_file.unlink(missing_ok=True)

    # move all files back to watch dir: listed first (not while the dir changes), one that cannot move does not stop
    # the others
    moved, failed = 0, 0
    for file in list(gather_target_files_from_dir(namer_config.failed_dir, namer_config, False)):
        if is_pack(file.target_directory, namer_config):
            logger.warning('Not retried, directory holds several movies: {}', file.target_directory)
            continue

        target = file.target_directory.name if file.parsed_dir_name and file.target_directory else file.target_movie_file.name
        back = free_path(namer_config.watch_dir / target)
        _RETRIED.add(back)
        try:
            move_file(namer_config.failed_dir / target, back)
            moved += 1
        except OSError as error:
            _RETRIED.discard(back)
            failed += 1
            logger.error('Could not retry {}: {}', target, error)

    logger.info('Retry failed items: {} moved back, {} could not move', moved, failed)


_DAY_ALIASES = {
    'mon': 'monday', 'monday': 'monday',
    'tue': 'tuesday', 'tues': 'tuesday', 'tuesday': 'tuesday',
    'wed': 'wednesday', 'weds': 'wednesday', 'wednesday': 'wednesday',
    'thu': 'thursday', 'thur': 'thursday', 'thurs': 'thursday', 'thursday': 'thursday',
    'fri': 'friday', 'friday': 'friday',
    'sat': 'saturday', 'saturday': 'saturday',
    'sun': 'sunday', 'sunday': 'sunday',
}
_HHMM_RE = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')


class RetrySchedule(NamedTuple):
    mode: str
    time: Optional[str]
    day: Optional[str]


def parse_retry_time(value: Optional[str]) -> RetrySchedule:
    """
    Parse a retry_time config string into a RetrySchedule.

    Accepted forms (case-insensitive, whitespace-tolerant):
        None / ''           -> disabled (defensive; blank configs are auto-filled earlier)
        'disabled'          -> disabled
        'HH:MM'             -> daily at HH:MM
        'daily HH:MM'       -> daily at HH:MM (explicit)
        'weekly HH:MM'      -> weekly on Monday at HH:MM
        'weekly DAY HH:MM'  -> weekly on DAY at HH:MM (DAY = mon|tue|wed|thu|fri|sat|sun, or full name)

    Raises ValueError on anything else.
    """
    if value is None:
        return RetrySchedule('disabled', None, None)

    tokens = value.strip().lower().split()
    if not tokens:
        return RetrySchedule('disabled', None, None)

    if len(tokens) == 1:
        only = tokens[0]
        if only == 'disabled':
            return RetrySchedule('disabled', None, None)
        if _HHMM_RE.match(only):
            return RetrySchedule('daily', only, None)

    elif tokens[0] == 'daily' and len(tokens) == 2 and _HHMM_RE.match(tokens[1]):
        return RetrySchedule('daily', tokens[1], None)

    elif tokens[0] == 'weekly':
        if len(tokens) == 2 and _HHMM_RE.match(tokens[1]):
            return RetrySchedule('weekly', tokens[1], 'monday')
        if len(tokens) == 3 and tokens[1] in _DAY_ALIASES and _HHMM_RE.match(tokens[2]):
            return RetrySchedule('weekly', tokens[2], _DAY_ALIASES[tokens[1]])

    raise ValueError(
        f"retry_time: cannot parse {value!r}; expected 'HH:MM', 'disabled', "
        f"'daily HH:MM', 'weekly HH:MM', or 'weekly DAY HH:MM'"
    )


def _schedule_retry(parsed: RetrySchedule, namer_watchdog_config: NamerConfig) -> None:
    """Register the retry job on the module-global schedule based on the parsed mode."""
    if parsed.mode == 'disabled':
        logger.info('retry_time: disabled — no retry job will be scheduled')
        return
    if parsed.mode == 'daily':
        logger.info('retry_time: daily at {}', parsed.time)
        schedule.every().day.at(parsed.time).do(lambda: retry_failed(namer_watchdog_config))
        return
    if parsed.mode == 'weekly':
        logger.info('retry_time: weekly on {} at {}', parsed.day, parsed.time)
        weekday_scheduler = getattr(schedule.every(), parsed.day)
        weekday_scheduler.at(parsed.time).do(lambda: retry_failed(namer_watchdog_config))
        return


def is_fs_case_sensitive():
    """
    Create a temporary file to determine if a filesystem is case-sensitive, or not.
    """
    with tempfile.NamedTemporaryFile(prefix='TmP') as tmp_file:
        return not Path(tmp_file.name.lower()).is_file()


def _state_of(stat: os.stat_result) -> tuple:
    # the ctime alone is not enough: within a few milliseconds it stays the same
    return stat.st_ino, stat.st_dev, stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size


class Snapshot(DirectorySnapshot):
    """
    Asks for the time of creation of new and changed files only. The library does so for every file in each scan, more than
    half of the time it took. A file replaced by another one has a new ctime, even under the same inode.
    """

    def __init__(self, path: str, previous: Optional['Snapshot'], **kwargs):
        self.__previous = previous
        self.__previous_paths = previous.paths if previous is not None else set()  # a new set on each access
        self.__known: Dict[str, Optional[int]] = {}
        super().__init__(path, **kwargs)
        self.__previous, self.__previous_paths = None, set()  # or each one would keep all before it in memory

    def birthtime(self, path):
        if path in self.__known:
            return self.__known[path]

        if self.__previous is not None and path in self.__previous_paths:
            if _state_of(self.__previous.stat_info(path)) == _state_of(self.stat_info(path)):
                self.__known[path] = self.__previous.birthtime(path)
                return self.__known[path]

        return super().birthtime(path)


class NoticingEmitter(PollingEmitter):
    """Notes on each event when it was seen: the events are worked off one after the other, some much later."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__last: Optional[Snapshot] = None
        self._take_snapshot = self.__snapshot

    def __snapshot(self) -> Snapshot:
        self.__last = Snapshot(self.watch.path, self.__last, recursive=self.watch.is_recursive)
        return self.__last

    def queue_event(self, event: FileSystemEvent) -> None:
        event.noticed = time.time()  # type: ignore[attr-defined]
        super().queue_event(event)


def _extra_wait(file: Path, noticed: float, seconds: float) -> float:
    """
    What is left of the extra seconds. They count from the moment the movie was seen complete, so movies that arrived
    together wait together (one after the other, 56 of them kept namer-usenet waiting for 28 minutes).
    """
    now = time.time()
    stat = file.stat()
    complete = min(max(noticed, stat.st_ctime, stat.st_mtime + QUIET_SECONDS), now)  # clocks of a NAS may be ahead
    return max(complete + seconds - now, 0)


class Arriving(NamedTuple):
    movie: Path
    files: Dict[Path, Tuple[int, float]]
    unchanged_since: float


def _files_of(directory: Path) -> Dict[Path, Tuple[int, float]]:
    files = {}
    for file in directory.rglob('*'):
        with suppress(FileNotFoundError):
            stat = file.lstat()
            if not file.is_dir():
                files[file] = (stat.st_size, stat.st_mtime)

    return files


def without_long_prefix(path: Path) -> Path:
    """
    Python 3.13 on Windows resolves a file deleted a moment ago to the long form \\\\?\\C:\\... (\\\\?\\UNC\\server\\...), which is
    not relative to the watch dir.
    """
    text = str(path)
    if text.startswith('\\\\?\\UNC\\'):
        return Path('\\\\' + text[8:])
    if text.startswith('\\\\?\\'):
        return Path(text[4:])
    return path


class MovieEventHandler(PatternMatchingEventHandler):
    """
    When a new movie file is detected, this class handles the event,
    and passes off the processing to the handler() function above.
    """

    __namer_config: NamerConfig
    __command_queue: Queue

    def __init__(self, namer_config: NamerConfig, enqueue_work_fn, command_queue: Queue):
        super().__init__(patterns=['**/*.*'], case_sensitive=is_fs_case_sensitive(), ignore_directories=True, ignore_patterns=None)
        self.__namer_config = namer_config
        self.__enqueue_work_fn = enqueue_work_fn
        self.__command_queue = command_queue
        self.__packs_reported = set()
        self.__formats_reported = set()
        self.__arriving: Dict[Path, Arriving] = {}
        self.__lock = RLock()

    @logger.catch  # an error here would end the observer thread: namer ran on, but never saw a new file again
    def on_any_event(self, event: FileSystemEvent):
        if isinstance(event, (FileModifiedEvent, FileAttribEvent)):
            return

        if isinstance(event, FileSystemMovedEvent):
            file_path = event.dest_path
        else:
            file_path = event.src_path

        if not file_path:
            return

        if isinstance(file_path, bytes):
            file_path = file_path.decode('UTF-8')

        path = without_long_prefix(Path(file_path).resolve())
        if not path.is_relative_to(self.__namer_config.watch_dir):
            logger.error('file should be in watch dir {}', path)
            return

        relative_path = str(path.relative_to(self.__namer_config.watch_dir))

        if self.__namer_config.ignored_dir_regex.search(relative_path):
            return

        if not is_interesting_movie(path, self.__namer_config):
            self.report_ignored_format(path)
            return

        if not done_copying(path):
            return

        logger.info('watchdog process called for {}', relative_path)

        # Extra wait time in case other files are copied in as well.
        if self.__namer_config.del_other_files:
            try:
                wait = _extra_wait(path, getattr(event, 'noticed', time.time()), self.__namer_config.extra_sleep_time)
            except FileNotFoundError:
                return  # taken away meanwhile

            if STOPPING.wait(wait):
                return  # left for the next start

        if self.__namer_config.queue_limit > 0:
            while self.__command_queue.qsize() >= self.__namer_config.queue_limit:
                time.sleep(self.__namer_config.queue_sleep_time)

        self.prepare_file_for_processing(path)

    def report_ignored_format(self, path: Path):
        """
        Says once per extension that its movies stay where they are, else nobody notices. The same for each one without a name.
        """
        if is_nameless(path):
            if is_movie_of_ignored_format(path, self.__namer_config):
                logger.warning('Ignored, the movie has no name before its extension, please rename it: {}', path)
            return

        extension = path.suffix.lower()[1:]
        if extension not in self.__formats_reported and is_movie_of_ignored_format(path, self.__namer_config):
            self.__formats_reported.add(extension)
            logger.warning("Movies of the format '{}' are ignored, it is missing in target_extensions: {}", extension, path)

    @logger.catch
    def prepare_file_for_processing(self, path: Path) -> Optional[Path]:
        """
        Moves the movie (with its directory) to the work dir and queues it. Returns the directory if that is a pack, which stays.
        """
        with self.__lock:  # the observer and the thread for arriving directories
            return self.__prepare(path)

    def __prepare(self, path: Path) -> Optional[Path]:
        command = make_command_relative_to(input_dir=path, relative_to=self.__namer_config.watch_dir, config=self.__namer_config)
        if command and is_pack(command.target_directory, self.__namer_config):
            # every file of a pack sends events: say it once per directory, not for each of them (hundreds a day)
            if command.target_directory not in self.__packs_reported:
                self.__packs_reported.add(command.target_directory)
                logger.warning('Not processed, directory holds several movies: {}', command.target_directory)
            self.__arriving.pop(command.target_directory, None)
            return command.target_directory

        if command and command.target_directory and not self.__has_arrived(command.target_directory, path):
            return None

        working_command = move_command_files(command, self.__namer_config.work_dir)
        if command and command.input_file in _RETRIED:
            _RETRIED.discard(command.input_file)
            if working_command is not None:
                working_command.retried = True
        if working_command is not None:
            self.__enqueue_work_fn(working_command)

        return None

    def __has_arrived(self, directory: Path, movie: Path) -> bool:
        """
        Whether nothing in the directory has changed for a while. The movie is complete, but the others of a pack may still
        be copied in: the directory was moved away from under rsync, which could not finish them. With del_other_files
        they would be deleted, so it has to be as long as the extra wait then.
        """
        seconds = max(QUIET_SECONDS, self.__namer_config.extra_sleep_time or 0) if self.__namer_config.del_other_files else QUIET_SECONDS
        files, now = _files_of(directory), time.time()
        before = self.__arriving.get(directory)
        # or seen unchanged that long: the time of change may lie in the future
        seen_unchanged = before is not None and before.files == files and time.monotonic() - before.unchanged_since >= seconds
        if seen_unchanged or all(now - changed >= seconds for _, changed in files.values()):
            self.__arriving.pop(directory, None)
            return True

        if before is None:
            logger.info('Still arriving, taken up once nothing in it changes for {} seconds: {}', seconds, directory)
        if before is None or before.files != files:
            self.__arriving[directory] = Arriving(movie, files, time.monotonic())
        return False

    def take_up_arrived(self):
        """
        Looks again at the directories that were still arriving: their last file need not be a movie, so no event tells.
        """
        for directory, arriving in list(self.__arriving.items()):
            if STOPPING.is_set() or 0 < self.__namer_config.queue_limit <= self.__command_queue.qsize():
                return

            if arriving.movie.is_file():
                self.prepare_file_for_processing(arriving.movie)
            else:
                self.__arriving.pop(directory, None)


class MovieWatcher:
    """
    Watches a configured dir for new files and attempts
    to process them and move to a destination dir.

    If a failure occurs moves the new files to a failed dir.

    See NamerConfig
    """

    def enqueue_work(self, command: Command):
        if command is None:
            raise ValueError('Command cannot be None')

        if self.__stopped:
            raise RuntimeError('Command not added to work queue, server is stopping')

        if self.__command_queue.holds(command):
            return

        self.__command_queue.put(command)

    def __processing_thread(self):
        while True:
            command = self.__command_queue.get()
            if command is None:
                logger.info('Marking None task as done')
                self.__command_queue.task_done()
                break

            if not self.__terminating:  # else it stays in the work dir and is taken up at the next start
                handle(command)
            self.__command_queue.task_done()

        # Throw away any items after the None item is processed.
        with self.__command_queue.mutex:
            self.__command_queue.queue.clear()

        logger.info('exit processing_thread')

    def __init__(self, namer_config: NamerConfig):
        self.__started = False
        self.__stopped = False
        self.__terminating = False
        self.__watch_dir_lost = False
        self.__namer_config = namer_config
        self.__src_path = namer_config.watch_dir
        self.__event_observer = BaseObserver(NoticingEmitter, timeout=max(1, self.__namer_config.watch_poll_seconds or 10))
        self.__webserver: Optional[NamerWebServer] = None
        self.__command_queue: CommandQueue = CommandQueue(maxsize=self.__namer_config.queue_limit)
        self.__worker_thread: Thread = Thread(target=self.__processing_thread, daemon=True)
        self.__event_handler = MovieEventHandler(namer_config, self.enqueue_work, self.__command_queue)
        self.__background_thread: Optional[Thread] = None
        self.__arriving_thread: Optional[Thread] = None
        self.__no_more_arriving = Event()

    def get_config(self) -> NamerConfig:
        return self.__namer_config

    def run(self):
        """
        Checks for new files in 3 second intervals,
        needed if running in docker as events aren't properly passed in.
        """
        if not self.__started:
            # The web server first: queueing the files waiting at startup takes long with thousands of them, and the
            # health check asks the web server (namer-usenet was 'unhealthy' for the whole of it)
            if self.__namer_config.web:
                self.__webserver = NamerWebServer(self.__namer_config, self.__command_queue)
                self.__webserver.start()
                if self.__namer_config.write_namer_failed_log and self.__namer_config.add_columns_from_log:
                    Thread(target=warm_up_failed_files, args=(self.__namer_config,), daemon=True).start()
            if threading.current_thread() is threading.main_thread():
                signal.signal(signal.SIGTERM, lambda signum, frame: self.terminate())
            self.start()

            try:
                while not self.__stopped and not self.__terminating:
                    schedule.run_pending()
                    self.__keep_watching()
                    time.sleep(1)
                self.stop()
            except KeyboardInterrupt:
                self.terminate()
                self.stop()

            self.__started = False
            self.__stopped = False

    def __enter__(self):
        self.__background_thread = Thread(target=self.run)
        self.__background_thread.start()

        tries = 0
        while not self.get_web_port() and tries < 20:
            time.sleep(0.2)
            tries += 1

        if self.__namer_config.web and self.get_web_port() is None:
            raise RuntimeError('application did not get assigned a port within 4 seconds.')

        return self

    def __simple_exit__(self):
        self.stop()
        if self.__background_thread:
            logger.info('Background thread join')
            self.__background_thread.join()
            logger.info('Background thread joined')
            self.__background_thread = None

    def __exit__(self, exc_type, exc_value, traceback):
        self.__simple_exit__()

    def start(self):
        """
        starts a background thread to check for files.
        """
        config = self.__namer_config
        logger.info('Start porndb scene watcher.... watching: {}', config.watch_dir)

        if os.environ.get('PROJECT_VERSION'):
            project_version = os.environ.get('PROJECT_VERSION')
            print(f'Namer version: {project_version}')

        if os.environ.get('BUILD_DATE'):
            build_date = os.environ.get('BUILD_DATE')
            print(f'Built on: {build_date}')

        if os.environ.get('GIT_HASH'):
            git_hash = os.environ.get('GIT_HASH')
            print(f'Git Hash: {git_hash}')

        STOPPING.clear()
        self.__schedule()
        self.__event_observer.start()
        self.__worker_thread.start()
        self.__arriving_thread = Thread(target=self.__take_up_arrived, daemon=True)
        self.__arriving_thread.start()

        self.__take_up_existing_files()

    def __take_up_arrived(self):
        while not self.__no_more_arriving.wait(COPY_CHECK_SECONDS):
            with logger.catch():  # an error must not end the thread
                self.__event_handler.take_up_arrived()

    def __take_up_existing_files(self):
        """
        touch all existing movie files. One that vanishes meanwhile does not keep the others from being taken up.
        """
        files = []
        with suppress(FileNotFoundError):
            for file in self.__namer_config.watch_dir.rglob('**/*.*'):
                files.append(file)

        # to judge a pack takes a look at all of its files: once is enough, not for each movie in it
        packs = set()
        for file in files:
            try:
                file = file.resolve()
                if not file.is_relative_to(self.__namer_config.watch_dir):
                    # a link pointing out of the watch dir: skipped, the files after it are still taken up
                    logger.error('file should be in watch dir {}', file)
                    continue

                relative = file.relative_to(self.__namer_config.watch_dir)
                if self.__namer_config.watch_dir / relative.parts[0] in packs:
                    continue

                relative_path = str(relative)
                if self.__namer_config.ignored_dir_regex.search(relative_path):
                    continue

                if not is_interesting_movie(file, self.__namer_config):
                    self.__event_handler.report_ignored_format(file)
                elif done_copying(file):
                    packs.add(self.__event_handler.prepare_file_for_processing(file))
            except OSError as error:
                logger.warning('Could not take up {}: {}', file, error)

    def __keep_watching(self):
        """
        The observer gives up for good once the watch dir is gone for a moment (network share, remounted disk): watch
        it again as soon as it is back.
        """
        if any(emitter.is_alive() for emitter in self.__event_observer.emitters):
            return

        if not self.__watch_dir_lost:
            self.__watch_dir_lost = True
            logger.error('The watch dir is gone, waiting for it to come back: {}', self.__src_path)

        if not self.__src_path.is_dir():
            return

        try:
            self.__event_observer.unschedule_all()
            self.__schedule()
        except OSError as error:
            logger.warning('Could not watch {} again: {}', self.__src_path, error)
            return

        self.__watch_dir_lost = False
        logger.info('The watch dir is back: {}', self.__src_path)
        self.__take_up_existing_files()

    def terminate(self):
        """
        Asked to stop (docker stop sends SIGTERM): the file being processed is finished, the files still queued stay in
        the work dir and go back to the watch dir at the next start (return_work_dir_leftovers). Before, docker
        killed namer after its grace period whatever it was writing (2026-11-30: a video cut off while tagging), and
        stop() worked off the whole queue first.
        """
        if not self.__terminating:
            self.__terminating = True
            STOPPING.set()
            logger.warning('Stopping: the file being processed is finished, {} queued files wait for the next start', self.__command_queue.qsize())

    def stop(self):
        """
        stops a background thread to check for files.
        Waits for the event processor to complete.
        """
        if not self.__stopped:
            self.__stopped = True
            logger.debug('Exiting watchdog')

            self.__event_observer.stop()
            logger.debug('Observer stop')

            self.__event_observer.join()
            logger.debug('Observer join')

            self.__no_more_arriving.set()
            if self.__arriving_thread:
                self.__arriving_thread.join()

            if self.__webserver:
                logger.info('Webserver stop')
                self.__webserver.stop()

            self.__command_queue.put(None)

            # let the thread processing work items complete.
            self.__worker_thread.join()
            logger.debug('Command queue None')

            test = os.environ.get('PYTEST_CURRENT_TEST', '')
            logger.debug(f'{test}: Command join')

            items = list(map(lambda x: x.get_command_target() if x else None, self.__command_queue.queue))
            logger.info(f'Waiting for items to process {items}')
            # we already wait for the worker thread.
            # self.__command_queue.join()
            logger.debug('Command joined')

    def get_web_port(self) -> Optional[int]:
        if self.__webserver is not None:
            return self.__webserver.get_effective_port()

        return None

    def __schedule(self):
        self.__event_observer.schedule(self.__event_handler, str(self.__src_path), recursive=True)


def return_work_dir_leftovers(config: NamerConfig):
    """
    Entries left in the work dir by a namer that was stopped or killed while processing go back to the watch dir.
    namer never takes them up there, and refuses to start while they hold more than min_file_size: a restart loop
    (exit 255) that kept namer-usenet down for days. Nothing has been written to them in the work dir yet: they are
    tagged only after moving on to the destination. A conversion cut off leaves its unfinished output, that is deleted.
    """
    work_dir, watch_dir = config.work_dir, config.watch_dir
    if not work_dir or not watch_dir or not work_dir.is_dir() or not watch_dir.is_dir() or work_dir == watch_dir:
        return

    for part in list(work_dir.rglob(f'*{PART_SUFFIX}')):
        logger.warning('Deleting the unfinished conversion {}', part)
        with contextlib.suppress(OSError):
            part.unlink()

    for entry in sorted(work_dir.iterdir()):
        target = free_path(watch_dir / entry.name)
        try:
            move_file(entry, target)
        except OSError as error:
            logger.error('Could not return {} from the work dir: {}', entry, error)
            continue
        logger.warning('Returned {} from the work dir to {}', entry, target)


def _state(part: Path) -> Optional[Tuple[int, int]]:
    with contextlib.suppress(OSError):
        stat = part.stat()
        return stat.st_size, stat.st_mtime_ns

    return None


@logger.catch
def delete_abandoned_parts(parts: List[Path], seconds: float = 60):
    """
    A namer killed while writing leaves an unfinished file as large as the movie. Only what does not change any more is
    deleted: several namers may share a destination, and another one be writing it. If that only paused, it fails to
    replace the movie and leaves it as it is.
    """
    before = {part: _state(part) for part in parts}
    if not any(before.values()):
        seconds = 0
    if STOPPING.wait(seconds):
        return

    for part, state in before.items():
        try:
            if state and _state(part) == state:
                part.unlink(missing_ok=True)
                logger.warning('Deleted the unfinished file {}', part)
            forget(part)
        except OSError as error:
            logger.warning('Could not delete the unfinished file {}: {}', part, error)


def create_watcher(namer_watchdog_config: NamerConfig) -> MovieWatcher:
    """
    Configure and start a watchdog looking for new Movies.
    """
    logger.info(namer_watchdog_config)

    return_work_dir_leftovers(namer_watchdog_config)

    if not verify_configuration(namer_watchdog_config, PartialFormatter()):
        sys.exit(-1)

    user = get_user_info(namer_watchdog_config)
    if not user:
        sys.exit(-1)

    logger.info('Logged as {name} ({id})'.format(**user))

    schedule.clear()
    _schedule_retry(parse_retry_time(namer_watchdog_config.retry_time), namer_watchdog_config)

    movie_watcher = MovieWatcher(namer_watchdog_config)

    return movie_watcher


def main(config: NamerConfig):
    level = 'DEBUG' if config.debug else 'INFO'
    logger.add(sys.stdout, format=config.console_format, level=level, diagnose=config.diagnose_errors)
    if config.web:
        # never with the values of the variables: the token may be among them
        logger.add(recent_log.write, format='{message}', level=level, diagnose=False)

    # read first: the next line may move files already
    left_over = keep_journal(config.database_path / 'namer_unfinished.json' if config.database_path else None)
    watcher = create_watcher(config)
    if left_over:
        Thread(target=delete_abandoned_parts, args=(left_over,), daemon=True).start()
    if config.stash_enabled and config.stash_url:
        Thread(target=stash.run, args=(config, STOPPING), daemon=True).start()
    watcher.run()

"""
Pictures of failed movies for the review page, taken in the background while the page is looked at.
"""

import hashlib
import os
import re
import shutil
import time
from collections import deque
from pathlib import Path
from threading import Condition, Event, Thread
from typing import Deque, Dict, List, Optional, Set, Tuple

from loguru import logger

from namer.command import gather_target_files_from_dir
from namer.configuration import NamerConfig
from namer.videophash.videophash import LEAD_SECONDS, is_mpeg_container
from namer.web.actions import movie_duration

MOST_STILLS = 24
WIDTH = 640
_WORKERS = 2
_CLEAN_UP_SECONDS = 24 * 60 * 60
_KEPT_AT_LEAST_SECONDS = 60 * 60
_DIRECTORY = re.compile(r'[0-9a-f]{32}')

READY, WAITING, MISSING = 'ready', 'waiting', 'missing'


class Stills:
    """
    Two movies at once, those of the page opened last first. The pictures are kept in database_path until the movie is gone.
    """

    def __init__(self, config: NamerConfig):
        self.__config = config
        self.__root = Path(config.database_path) / 'stills'
        self.__waiting: Deque[Path] = deque()
        self.__in_work: Set[Path] = set()
        self.__failed: Set[Tuple[str, int]] = set()
        self.__changed = Condition()
        self.__stopped = Event()
        self.__workers: List[Thread] = []
        self.count = min(max(0, config.review_stills or 0), MOST_STILLS)

    def request(self, files: List[Path]):
        """Takes the place of what still waits: that was for a page nobody looks at any more"""
        with self.__changed:
            self.__waiting = deque(file for file in files if file not in self.__in_work) if self.count else deque()
            self.__wake_up()

    def states(self, file: Path) -> List[str]:
        """Of each picture whether it is there. A movie nobody asked for yet, as after a restart, is put in the queue"""
        key = self.key(file)
        if not key:
            return [MISSING] * self.count

        states = [self.__state(key, number) for number in range(self.count)]
        if WAITING in states:
            with self.__changed:
                if file not in self.__in_work and file not in self.__waiting:
                    self.__waiting.append(file)
                    self.__wake_up()
        return states

    def get(self, file: Path, number: int) -> Tuple[str, Optional[Path]]:
        """The state of one picture, and where it is"""
        states = self.states(file)
        if not 0 <= number < len(states):
            return MISSING, None
        key = self.key(file)
        return states[number], self.__picture(key, number) if key and states[number] == READY else None

    def key(self, file: Path) -> Optional[str]:
        """Another one once the movie was replaced, so it gets new pictures. None if it is gone"""
        try:
            stat = file.stat()
            relative = file.resolve().relative_to(self.__config.failed_dir.resolve())
        except (OSError, ValueError):
            return None
        return hashlib.sha256(f'{relative}|{stat.st_size}|{stat.st_mtime_ns}|{self.count}'.encode('UTF-8', 'surrogateescape')).hexdigest()[:32]

    def keep_clean(self):
        """Cleans up now and once a day, in the background"""

        def run():
            while not self.__stopped.is_set():
                try:
                    self.clean_up()
                except Exception as error:  # only wasted space
                    logger.warning('Could not clean up the stills: {}', error)
                self.__stopped.wait(_CLEAN_UP_SECONDS)

        Thread(target=run, daemon=True).start()

    def stop(self):
        """Ends the threads, after the picture they are at"""
        self.__stopped.set()
        with self.__changed:
            self.__waiting.clear()
            self.__changed.notify_all()

    def clean_up(self):
        """Removes the pictures of movies that are gone. Nothing, if there are no movies at all: maybe the directory is not mounted"""
        if not self.__root.is_dir():
            return

        directories = [path for path in self.__root.iterdir() if _DIRECTORY.fullmatch(path.name) and path.is_dir() and not path.is_symlink()]
        movies = [command.target_movie_file for command in gather_target_files_from_dir(self.__config.failed_dir, self.__config, False)] if directories else []
        if not movies:
            return

        needed = {self.key(movie) for movie in movies}
        for directory in directories:
            # a movie that came while the others were listed is not among them
            if directory.name not in needed and time.time() - directory.stat().st_mtime > _KEPT_AT_LEAST_SECONDS:
                shutil.rmtree(directory, ignore_errors=True)

    def __picture(self, key: str, number: int) -> Path:
        return self.__root / key / f'{number}.jpg'

    def __state(self, key: str, number: int) -> str:
        if self.__picture(key, number).is_file():
            return READY
        return MISSING if (key, number) in self.__failed else WAITING

    def __wake_up(self):
        """Only with the lock"""
        while self.__waiting and not self.__stopped.is_set() and len(self.__workers) < _WORKERS:
            worker = Thread(target=self.__work, daemon=True)
            self.__workers.append(worker)
            worker.start()
        self.__changed.notify_all()

    def __work(self):
        while True:
            with self.__changed:
                while not self.__waiting:
                    if self.__stopped.is_set():
                        return
                    self.__changed.wait()
                movie = self.__waiting.popleft()
                self.__in_work.add(movie)
            try:
                self.__take_pictures(movie)
            except Exception as error:  # the next movie may do
                logger.warning('No stills of {}: {}', movie, error)
                key = self.key(movie)
                if key:
                    self.__failed.update((key, number) for number in range(self.count))
            finally:
                with self.__changed:
                    self.__in_work.discard(movie)

    def __take_pictures(self, movie: Path):
        key = self.key(movie)
        missing = [number for number in range(self.count) if self.__state(key, number) == WAITING] if key else []
        if not key or not missing:
            return

        stat = movie.stat()
        duration = movie_duration(movie, stat.st_size, stat.st_mtime, self.__config)
        if not duration:
            raise ValueError('its runtime is unknown')

        lead = LEAD_SECONDS if is_mpeg_container(movie) else 0
        errors: Dict[int, Exception] = {}
        for number in missing:
            if self.__stopped.is_set():
                return
            target = self.__picture(key, number)
            part = target.with_suffix(f'.{os.getpid()}.part')
            try:
                image = self.__config.ffmpeg.extract_screenshot(movie, duration * (number + 0.5) / self.count, WIDTH, lead=lead)
                target.parent.mkdir(parents=True, exist_ok=True)
                image.convert('RGB').save(part, 'JPEG', quality=80)
                part.replace(target)
            except Exception as error:  # cut off or damaged there, the others may do
                part.unlink(missing_ok=True)
                errors[number] = error
                self.__failed.add((key, number))

        if errors:
            logger.warning('{} of {} stills of {} could not be taken: {}', len(errors), self.count, movie, next(iter(errors.values())))

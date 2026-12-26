"""
The latest messages of the log, kept in memory for the log page.
"""

from collections import deque
from itertools import islice
from threading import Lock
from typing import Any, Dict
from uuid import uuid4

# About an hour of an instance that works without a break
KEPT = 5000


class RecentLog:
    """A sink of loguru. Messages are numbered, so a page asks for those after the last one it has"""

    def __init__(self, kept: int = KEPT):
        self.__entries: deque = deque(maxlen=kept)
        self.__lock = Lock()
        self.__last = 0
        # The numbers start again with namer
        self.__run = uuid4().hex

    def write(self, message: Any):
        record = message.record
        with self.__lock:
            self.__last += 1
            self.__entries.append(
                {
                    'number': self.__last,
                    'time': record['time'].strftime('%Y-%m-%d %H:%M:%S'),
                    'level': record['level'].name,
                    'severity': record['level'].no,
                    'text': str(message).rstrip('\n'),  # with the stack trace, if there is one
                }
            )

    def after(self, number: int = 0, run: str = '') -> Dict:
        """The messages after this one, all that are kept if it is one of an earlier run"""
        with self.__lock:
            missing = self.__last - number if run == self.__run and 0 <= number <= self.__last else len(self.__entries)
            missing = min(missing, len(self.__entries))
            return {'run': self.__run, 'last': self.__last, 'entries': list(islice(self.__entries, len(self.__entries) - missing, None))}


recent_log = RecentLog()

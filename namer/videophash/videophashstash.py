import platform
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Optional

import orjson
from loguru import logger
from orjson import JSONDecodeError

from namer.videophash import PerceptualHash, return_perceptual_hash


class StashVideoPerceptualHash:
    __home_path: Path = Path(__file__).parent.parent
    __phash_path: Path = __home_path / 'tools'
    __phash_name: str = 'videohashes'
    __supported_arch: dict = {
        'amd64': 'amd64',
        'x86_64': 'amd64',
        'arm64': 'arm64',
        'aarch64': 'arm64',
        'arm': 'arm',
    }
    __phash_suffixes: dict = {
        'windows': '.exe',
        'linux': '-linux',
        'darwin': '-macos',
    }

    def __init__(self):
        if not self.__phash_path.is_dir():
            self.__phash_path.mkdir(exist_ok=True, parents=True)

        system = platform.system().lower()
        arch = platform.machine().lower()
        if arch not in self.__supported_arch.keys():
            raise SystemError(f'Unsupported architecture error {arch}')

        self.__phash_name += '-' + self.__supported_arch[arch] + self.__phash_suffixes[system]

    def install_ffmpeg(self) -> None:
        # videohasher installs ffmpeg next to itself by default, even if
        # there's nothing to process.
        self.__execute_stash_phash()

    def get_hashes(self, file: Path, **kwargs) -> Optional[PerceptualHash]:
        stat = file.stat()
        return self._get_stash_phash(file, stat.st_size, stat.st_mtime)

    @lru_cache(maxsize=1024)  # noqa: B019
    def _get_stash_phash(self, file: Path, file_size: int, file_update: float) -> Optional[PerceptualHash]:
        logger.info(f'Calculating phash for file "{file}"')
        return self.__execute_stash_phash(file)

    @staticmethod
    def __ffmpeg_dir() -> Optional[Path]:
        """
        The directory of the installed ffmpeg and ffprobe. videohashes takes an ffmpeg from the path only if it was
        built with certain options (--enable-libwebp ...), which Homebrew's is not, and then tries to download one from
        an address that is gone. In its working directory it takes any.
        """
        ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
        if ffmpeg and ffprobe and Path(ffmpeg).parent == Path(ffprobe).parent:
            return Path(ffmpeg).parent.absolute()

        return None

    def __execute_stash_phash(self, file: Optional[Path] = None) -> Optional[PerceptualHash]:
        output = None
        if not self.__phash_path:
            return output

        args = [
            str(self.__phash_path / self.__phash_name),
            '-json',
        ]

        if file:
            # fmt: off
            args.extend([
                '--video', str(file.resolve())
            ])

        with subprocess.Popen(args, cwd=self.__ffmpeg_dir(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True) as process:
            stdout, stderr = process.communicate()
            stdout, stderr = stdout.strip(), stderr.strip()

            success = process.returncode == 0
            if success:
                data = None
                try:
                    data = orjson.loads(stdout)
                except JSONDecodeError:
                    logger.error(stdout)
                    pass

                if data:
                    output = return_perceptual_hash(data['duration'], data['phash'].rjust(16, '0'), data['oshash'])
            else:
                logger.error(stderr)

        return output

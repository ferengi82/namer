import concurrent.futures
import os
import struct
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from loguru import logger
from PIL import Image

from namer.ffmpeg import FFMpeg
from namer.videophash import PerceptualHash, imagehash, return_perceptual_hash


def _cores() -> int:
    return len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else os.cpu_count() or 1


def default_workers(width: int, height: int) -> int:
    """
    How many screenshots to take at once: more than one per core is not faster, and more than 16 neither (on 32 cores
    8.9 and 8.6 s for a 4k movie), but each needs its memory. For 8k that is 0.8 GiB, and 8 take 37 s instead of 32.
    """
    return min(_cores(), 8 if width * height > 4096 * 2304 else 16)


MPEG_CONTAINERS = frozenset('mpg mpeg mpe vob ts m2ts mts m2t tp trp'.split())
# x264 sets a key picture at least every 250 pictures (10 s). Takes 1-8 s for a movie.
LEAD_SECONDS = 12


# Screenshots taken once more when they failed while the others did not: more fail where the movie is damaged
AGAIN = 5


def _reason(error: BaseException) -> str:
    """With what ffmpeg said: its last line"""
    said = getattr(error, 'stderr', None)
    lines = said.decode('UTF-8', 'replace').strip().splitlines() if isinstance(said, bytes) else []
    return f'{error} ({lines[-1]})' if lines else str(error)


def is_mpeg_container(file: Path) -> bool:
    return file.suffix.lower()[1:] in MPEG_CONTAINERS


class VideoPerceptualHash:
    __screenshot_width: int = 160
    __columns: int = 5
    __rows: int = 5

    __ffmpeg: FFMpeg

    def __init__(self, ffmpeg: FFMpeg):
        self.__ffmpeg = ffmpeg

    def get_hashes(self, file: Path, max_workers: Optional[int] = None, use_gpu: bool = False, exact: bool = False) -> Optional[PerceptualHash]:
        """
        exact: of the very pictures asked for, in MPEG_CONTAINERS too. Stash and the videohashes tool take later ones there.
        """
        lead = LEAD_SECONDS if exact and is_mpeg_container(file) else 0
        data = None

        probe = self.__ffmpeg.ffprobe(file)
        if not probe:
            return data

        video = probe.get_default_video_stream()
        if not max_workers:
            max_workers = default_workers(video.width or 0, video.height or 0) if video else default_workers(0, 0)

        # rounded as Stash does it: the screenshots have to be of the same moments
        duration = self.__rounded(probe.get_format().duration)
        phash = self.get_phash(file, duration, max_workers, use_gpu, lead)
        if not phash and video and 0 < video.duration < self.__last_screenshot(duration) + 1:
            # The sound goes on after the picture has ended (by hours in some files), so the last screenshots are empty.
            # The length of the picture gives the phash ThePornDB knows such movies by, together with the length of the file.
            phash = self.get_phash(file, self.__rounded(video.duration), max_workers, use_gpu, lead)

        if phash:
            file_oshash = self.get_oshash(file)

            data = return_perceptual_hash(duration, phash, file_oshash)

        return data

    @staticmethod
    def __rounded(duration: float) -> float:
        return int(Decimal(duration * 100).quantize(0, ROUND_HALF_UP)) / 100

    def __last_screenshot(self, duration: float) -> float:
        chunk_count = self.__columns * self.__rows
        return 0.05 * duration + (chunk_count - 1) * (0.9 * duration) / chunk_count

    def get_phash(self, file: Path, duration: float, max_workers: Optional[int], use_gpu: bool, lead: float = 0) -> Optional[imagehash.ImageHash]:
        stat = file.stat()
        return self._get_phash(file, duration, max_workers, use_gpu, lead, stat.st_size, stat.st_mtime)

    @lru_cache(maxsize=1024)  # noqa: B019
    def _get_phash(self, file: Path, duration: float, max_workers: Optional[int], use_gpu: bool, lead: float, file_size: int, file_update: float) -> Optional[imagehash.ImageHash]:
        logger.info(f'Calculating phash for file "{file}"')
        phash = self.__calculate_phash(file, duration, max_workers, use_gpu, lead)
        return phash

    def __calculate_phash(self, file: Path, duration: float, max_workers: Optional[int], use_gpu: bool, lead: float) -> Optional[imagehash.ImageHash]:
        phash = None

        thumbnail_image = self.__generate_image_thumbnail(file, duration, max_workers, use_gpu, lead)
        if thumbnail_image:
            phash = imagehash.phash(thumbnail_image)

        return phash

    def __generate_image_thumbnail(self, file: Path, duration: float, max_workers: Optional[int], use_gpu: bool, lead: float) -> Optional[Image.Image]:
        thumbnail_image = None

        thumbnail_list = self.__generate_thumbnails(file, duration, max_workers, use_gpu, lead)
        if thumbnail_list:
            thumbnail_image = self.__concat_images(thumbnail_list)

        return thumbnail_image

    def get_oshash(self, file: Path) -> str:
        stat = file.stat()
        return self._get_oshash(file, stat.st_size, stat.st_mtime)

    @lru_cache(maxsize=1024)  # noqa: B019
    def _get_oshash(self, file: Path, file_size: int, file_update: float) -> str:
        logger.info(f'Calculating oshash for file "{file}"')
        # size + sum of the first and the last 64 KiB as 64 bit numbers (opensubtitles.org), both overlap in tiny files
        chunk = min(file_size, 64 * 1024)
        with file.open('rb') as movie:
            head = movie.read(chunk)
            movie.seek(-chunk, os.SEEK_END)
            tail = movie.read(chunk)

        words = chunk // 8
        checksum = file_size + sum(struct.unpack(f'<{words}Q', head[: words * 8])) + sum(struct.unpack(f'<{words}Q', tail[: words * 8]))
        return f'{checksum & 0xFFFFFFFFFFFFFFFF:016x}'

    def __generate_thumbnails(self, file: Path, duration: float, max_workers: Optional[int], use_gpu: bool, lead: float) -> List[Image.Image]:
        chunk_count = self.__columns * self.__rows
        offset = 0.05 * duration
        step_size = (0.9 * duration) / chunk_count

        if duration / chunk_count < 0.03:
            return []

        queue = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            for idx in range(chunk_count):
                time = offset + (idx * step_size)
                future = executor.submit(self.__ffmpeg.extract_screenshot, file, time, self.__screenshot_width, use_gpu, lead)
                queue.append(future)

        concurrent.futures.wait(queue)
        images: List[Optional[Image.Image]] = [None if item.exception() else item.result() for item in queue]
        failed = [idx for idx, image in enumerate(images) if image is None]
        if 0 < len(failed) <= AGAIN:
            # one of the ffmpeg processes failed while the others did not (8k movies, while the host was busy): once more,
            # alone. A movie cut off or with its picture ending early fails again, in a moment
            for idx in failed:
                try:
                    images[idx] = self.__ffmpeg.extract_screenshot(file, offset + (idx * step_size), self.__screenshot_width, use_gpu, lead)
                except Exception:
                    pass

        missing = [idx for idx, image in enumerate(images) if image is None]
        if missing:
            # a damaged or cut off movie: no phash, the name may still find it
            error = queue[missing[0]].exception()
            logger.warning('Could not take the screenshots for a phash of "{}": {}', file, _reason(error) if error else 'no picture')
            return []

        return images  # type: ignore[return-value]

    def __concat_images(self, images: List[Image.Image]) -> Image.Image:
        width, height = images[0].size

        image_size = (width * self.__columns, height * self.__rows)
        image = Image.new('RGB', image_size)

        for row in range(self.__rows):
            for col in range(self.__columns):
                offset = width * col, height * row
                idx = row * self.__columns + col
                image.paste(images[idx], offset)

        return image

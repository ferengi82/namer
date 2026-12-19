import math
from typing import List

import numpy
from PIL import Image

try:
    # enable numpy array typing (py3.7+)
    import numpy.typing

    NDArray = numpy.typing.NDArray[numpy.bool_]
except (AttributeError, ImportError):
    NDArray = list  # type: ignore


class ImageHash:
    """
    Hash encapsulation. Can be used for dictionary keys and comparisons.
    """

    def __init__(self, binary_array: NDArray) -> None:
        self.hash = binary_array

    def __str__(self) -> str:
        return _binary_array_to_hex(self.hash.flatten())

    def __repr__(self) -> str:
        return repr(self.hash)

    def __sub__(self, other: 'ImageHash') -> int:
        if other is None:
            raise TypeError('Other hash must not be None.')

        if self.hash.size != other.hash.size:
            raise TypeError('ImageHashes must be of the same shape.', self.hash.shape, other.hash.shape)

        return numpy.count_nonzero(self.hash.flatten() != other.hash.flatten())

    def __eq__(self, other: object) -> bool:
        if other is None:
            return False

        return numpy.array_equal(self.hash.flatten(), other.hash.flatten())  # type: ignore

    def __ne__(self, other: object) -> bool:
        if other is None:
            return False

        return not numpy.array_equal(self.hash.flatten(), other.hash.flatten())  # type: ignore

    def __hash__(self) -> int:
        # this returns an 8-bit integer, intentionally shortening the information
        return sum([2 ** (i % 8) for i, v in enumerate(self.hash.flatten()) if v])

    def __len__(self) -> int:
        # Returns the bit length of the hash
        return self.hash.size


def _binary_array_to_hex(arr):
    """
    internal function to make a hex string out of a binary array.
    """
    bit_string = ''.join(str(b) for b in 1 * arr.flatten())
    width = int(numpy.ceil(len(bit_string) / 4))
    return '{:0>{width}x}'.format(int(bit_string, 2), width=width)


def hex_to_hash(hex_str: str) -> ImageHash:
    """
    Convert a stored hash (hex, as retrieved from str(Imagehash))
    back to an Imagehash object.

    Notes:
    1. This algorithm assumes all hashes are either
            bidimensional arrays with dimensions hash_size * hash_size,
            or one-dimensional arrays with dimensions binbits * 14.
    2. This algorithm does not work for hash_size < 2.
    """
    hash_size = int(numpy.sqrt(len(hex_str) * 4))
    # assert hash_size == numpy.sqrt(len(hex_str)*4)
    binary_array = '{:0>{width}b}'.format(int(hex_str, 16), width=hash_size * hash_size)
    bit_rows = [binary_array[i : i + hash_size] for i in range(0, len(binary_array), hash_size)]
    hash_array = numpy.array([[bool(int(d)) for d in row] for row in bit_rows])
    return ImageHash(hash_array)


def _resize_rows(pixels: numpy.ndarray, size: int) -> numpy.ndarray:
    """
    Bilinear resize along the last but one axis, with the 8 bit integer weights of github.com/nfnt/resize.
    """
    length = pixels.shape[-2]
    scale = length / size
    taps = 2 * max(math.ceil(scale), 1)
    factor = min(1 / scale, 1)

    output = numpy.empty((*pixels.shape[:-2], size, pixels.shape[-1]), dtype=numpy.int32)
    for idx in range(size):
        center = scale * (idx + 0.5) - 0.5
        start = int(center) - taps // 2 + 1
        center -= start
        weights = numpy.array([int(max(1 - abs((center - tap) * factor), 0) * 256) for tap in range(taps)], dtype=numpy.int32)
        source = numpy.clip(numpy.arange(start, start + taps), 0, length - 1)
        output[..., idx, :] = numpy.tensordot(pixels[..., source, :], weights, axes=([-2], [0])) // weights.sum()

    return output


def _cos(angle: float) -> float:
    """
    Cosine for 0..pi/2 as Go computes it (Cephes): math.cos differs in the last digit for a third of the values used.
    """
    octant = int(angle * (4 / math.pi))
    octant += octant & 1
    rest = ((angle - octant * 7.85398125648498535156e-1) - octant * 3.77489470793079817668e-8) - octant * 2.69515142907905952645e-15
    square = rest * rest

    result = 0.0
    if octant == 0:
        for factor in (-1.13585365213876817300e-11, 2.08757008419747316778e-9, -2.75573141792967388112e-7, 2.48015872888517045348e-5, -1.38888888888730564116e-3, 4.16666666666665929218e-2):
            result = result * square + factor
        return 1.0 - 0.5 * square + square * square * result

    for factor in (1.58962301576546568060e-10, -2.50507477628578072866e-8, 2.75573136213857245213e-6, -1.98412698295895385996e-4, 8.33333333332211858878e-3, -1.66666666666666307295e-1):
        result = result * square + factor
    return -(rest + rest * square * result)


def _dct(data: numpy.ndarray) -> numpy.ndarray:
    """
    Unscaled DCT-II along the last axis (Byeong Gi Lee, 1984), in the order of operations of goimagehash: pictures of
    one colour leave nothing but rounding errors, which have to be the same.
    """
    length = data.shape[-1]
    if length == 1:
        return data

    half = length // 2
    front, back = data[..., :half], data[..., : half - 1 : -1]
    cosines = numpy.array([_cos((idx + 0.5) * math.pi / length) * 2 for idx in range(half)])
    even, odd = _dct(front + back), _dct((front - back) / cosines)

    output = numpy.empty_like(data)
    output[..., 0::2] = even
    output[..., 1:-1:2] = odd[..., :-1] + odd[..., 1:]
    output[..., -1] = odd[..., -1]
    return output


def _median(values: List[float]) -> float:
    """
    The "median" of goimagehash. For an even count it takes the neighbour of the middle element without having sorted
    it, so this is often not quite the median, but all known hashes are made with it.
    """
    values = list(values)
    low, high, middle = 0, len(values) - 1, len(values) // 2
    while low < high:
        pivot = low // 2 + high // 2
        pivot_value = values[pivot]
        store = low
        values[pivot], values[high] = values[high], values[pivot]
        for idx in range(low, high):
            if values[idx] < pivot_value:
                values[store], values[idx] = values[idx], values[store]
                store += 1
        values[high], values[store] = values[store], values[high]
        if middle <= store:
            high = store
        else:
            low = store + 1

    return values[middle - 1] / 2 + values[middle] / 2


def phash(image: Image.Image) -> ImageHash:
    """
    Perceptual hash, bit by bit the one of github.com/corona10/goimagehash, which Stash and ThePornDB use.
    """
    pixels = numpy.asarray(image.convert('RGB'), dtype=numpy.int32)
    pixels = _resize_rows(pixels, 64)  # width
    pixels = _resize_rows(pixels.transpose(1, 0, 2), 64).transpose(1, 0, 2)  # height
    gray = 0.299 * pixels[..., 0] + 0.587 * pixels[..., 1] + 0.114 * pixels[..., 2]

    frequencies = _dct(_dct(gray).T).T[:8, :8]
    return ImageHash(frequencies > _median(frequencies.flatten().tolist()))

"""MUSE color descriptor, expressed with NumPy's multidimensional histogram."""
import numpy as np


def histograma_hsv(img):
    pixels = np.asarray(img.convert("RGB").convert("HSV")).reshape((-1, 3))
    if not len(pixels):
        raise ValueError("Empty image")
    counts, _ = np.histogramdd(pixels, bins=(8, 4, 4), range=[(0, 256)] * 3)
    return counts.ravel().astype(np.float32) / len(pixels)

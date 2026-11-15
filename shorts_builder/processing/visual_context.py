"""Compare visual context on each side of a potential moment boundary.

Multi-frame colour histograms are intentionally coarse. Camera-angle changes
can produce misleading scores; visual context is just one item of evidence.
"""
from __future__ import annotations

from collections import OrderedDict


class FrameSampler:
    def __init__(self, source, cache_size=180):
        try:
            import cv2
        except ImportError as exc:
            raise RuntimeError("Smart Detection requires opencv-python.") from exc
        self.cv2 = cv2
        self.stream = cv2.VideoCapture(str(source))
        if not self.stream.isOpened():
            raise RuntimeError("Could not open source video for visual context.")
        self.cache = OrderedDict()
        self.cache_size = cache_size

    def close(self):
        self.stream.release()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def frame(self, seconds):
        key = max(0.0, round(float(seconds), 2))
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        self.stream.set(self.cv2.CAP_PROP_POS_MSEC, key*1000)
        ok, frame = self.stream.read()
        if not ok:
            return None
        frame = self.cv2.resize(frame, (160, 90))
        self.cache[key] = frame
        if len(self.cache) > self.cache_size:
            self.cache.popitem(last=False)
        return frame

    def jpeg(self, second):
        frame = self.frame(second)
        if frame is None:
            return None
        ok, buffer = self.cv2.imencode(
            ".jpg", frame, [int(self.cv2.IMWRITE_JPEG_QUALITY), 70])
        return buffer.tobytes() if ok else None

    def _hist(self, frame):
        if frame is None:
            return None
        hsv = self.cv2.cvtColor(frame, self.cv2.COLOR_BGR2HSV)
        hist = self.cv2.calcHist([hsv], [0, 1], None, [12, 10], [0, 180, 0, 256])
        return self.cv2.normalize(hist, hist).flatten()

    def visual_shift(self, second, duration):
        """Compare several frames from two time windows rather than one cut."""
        before = [self._hist(self.frame(second-delta))
                  for delta in (7, 4, 1.5) if second-delta >= 0]
        after = [self._hist(self.frame(second+delta))
                 for delta in (1.5, 4, 7) if second+delta < duration]
        before = [v for v in before if v is not None]
        after = [v for v in after if v is not None]
        if not before or not after:
            return None
        import numpy as np
        a = np.mean(before, axis=0).astype("float32")
        b = np.mean(after, axis=0).astype("float32")
        # Similarity: 1 = same histogram, 0 = highly different.
        similarity = float(np.dot(a, b)/(np.linalg.norm(a)*np.linalg.norm(b)+1e-9))
        # Stretch into a useful 0-1 difference range.
        return round(max(0.0, min(1.0, (1-similarity)*2.0)), 3)

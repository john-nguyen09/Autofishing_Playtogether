"""Keeps a log of every mining run, with small pictures of anything unusual.

    output/logs/20261217-183331-ld0/log.txt                     everything the window shows (ld0: LDPlayer index 0)
    output/logs/20261217-183331-ld0/090439-wrong-spot-3.jpg     picture 3 of the seconds leading up to it

Pictures are half size JPEGs (about 15 KB). The oldest runs are deleted once the folder passes MAX_MB.
"""
import collections, os, shutil, threading, time
import cv2

MAX_MB = 200
KEEP = 8                                   # pictures leading up to an event
EVERY = 1.                                 # seconds between them


class RunLog:
    cleaning = threading.Lock()            # several windows can start at once

    def __init__(self, root, index):
        self.frames = collections.deque(maxlen=KEEP)   # (time, small picture)
        self.last = None
        self.saved = {}                    # event name -> when it was last saved
        with self.cleaning:
            self._clean(root)
        self.dir = os.path.join(root, time.strftime("%Y%m%d-%H%M%S-") + "ld%d" % index)
        os.makedirs(self.dir, exist_ok=True)

    @staticmethod
    def _clean(root):
        if not os.path.isdir(root):
            return
        size = lambda d: sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d))
        runs = [os.path.join(root, d) for d in sorted(os.listdir(root)) if os.path.isdir(os.path.join(root, d))]
        sizes = [size(d) for d in runs]
        while runs and sum(sizes) > MAX_MB * 1e6:
            shutil.rmtree(runs.pop(0), ignore_errors=True)
            sizes.pop(0)

    def line(self, text):
        with open(os.path.join(self.dir, "log.txt"), "a", encoding="utf8") as f:
            f.write(text + "\n")

    def frame(self, f):
        """Called with every screenshot; remembers one a second."""
        self.last = f
        if not self.frames or time.time() - self.frames[-1][0] >= EVERY:
            self.frames.append((time.time(), self._small(f)))

    @staticmethod
    def _small(f):
        return cv2.resize(f, (480, 270), interpolation=cv2.INTER_AREA)

    def event(self, name, lead_up=True, gap=0):
        """Save the current picture, and the seconds before it. gap: skip if saved less than this long ago."""
        if self.last is None or time.time() - self.saved.get(name, 0) < gap:
            return False
        self.saved[name] = time.time()
        pics = [p for _, p in self.frames] if lead_up else []
        base = os.path.join(self.dir, time.strftime("%H%M%S-") + name)
        for i, p in enumerate(pics + [self._small(self.last)]):
            cv2.imwrite("%s-%d.jpg" % (base, i + 1), p, [cv2.IMWRITE_JPEG_QUALITY, 60])
        return True

"""Reads where the character is straight from LDPlayer's memory. Read-only.

The game keeps about 70 live copies of the position, as three floats (x, height, z). Rather than relying
on where they are, which changes with every restart or update, we look for the position the map shows,
walk a little, and keep the copies that moved along. They agree to about 0.1 units.

Some copies have the camera's position right behind them (made for drawing the picture), which gives the
exact direction the camera looks in.
"""
import math, time
import numpy as np

KEEP = 15                                  # copies to watch


class PosMemory:
    def __init__(self, ring):
        self.mem, self.at = ring, []       # RingMemory does the reading
        self.cams, self.last = [], None    # copies followed by the camera; (time, position) of the last reading
        self.reach = 0                     # how far behind us the camera is

    def find(self, x, z, tol=.8, keep_going=lambda: None):
        """Remember every place that holds (x, anything, z). Returns how many."""
        self.at = []
        with np.errstate(all="ignore"):
            for base, size in self.mem._blocks():
                keep_going()
                d = self.mem.read(base, size)
                if d is None:
                    continue
                v = d[:size // 4 * 4].view(np.float32)
                i = np.flatnonzero(np.abs(v[:-2] - x) < tol)
                i = i[(np.abs(v[i + 2] - z) < tol) & (np.abs(v[i + 1]) < 200)]
                self.at += [base + int(k) * 4 for k in i]
        return len(self.at)

    def _all(self):
        out = np.full((len(self.at), 2), np.nan)
        for k, a in enumerate(self.at):
            d = self.mem.read(a, 12)
            if d is not None:
                out[k] = d.view(np.float32)[[0, 2]].astype(np.float64)
        return out

    def sample(self):
        """One reading of every candidate, for confirm()."""
        return self._all()

    def confirm(self, samples, stick):
        """Given readings taken while walking with the joystick in direction stick, keep the copies that moved
        together. True if it worked."""
        v = np.array(samples)                                  # time, candidate, (x, z)
        with np.errstate(all="ignore"):
            moved = np.hypot(*(v[-1] - v[0]).T)
            ok = np.isfinite(v).all((0, 2)) & (moved > 2) & (moved < 8)
        if ok.sum() < 3:
            return False
        path = np.median(v[:, ok], 1)
        err = np.where(ok, np.abs(v - path[:, None]).max(2).mean(0), np.inf)
        best = [k for k in np.argsort(err) if err[k] < .12]
        if len(best) < 3:
            return False
        self.cams = []
        went = path[-1] - path[0]          # where the camera must be looking, judging by this walk
        yaw = math.atan2(-went[1], went[0]) - math.atan2(stick[1], stick[0])
        for k in best:
            c = self._camera(self.at[k])
            if c is not None and 1.5 < np.hypot(*c) < 15 and math.cos(math.atan2(c[1], -c[0]) + math.pi / 2 - yaw) > .9:
                self.cams.append((self.at[k], c))
        if self.cams:                      # the real ones agree with each other
            c = np.array([c / np.hypot(*c) for _, c in self.cams])
            agree = [(np.abs(c - x).max(1) < .05).sum() for x in c]
            x = c[int(np.argmax(agree))]
            self.reach = np.hypot(*self.cams[int(np.argmax(agree))][1])
            self.cams = [a for (a, _), y in zip(self.cams, c) if np.abs(y - x).max() < .05] if max(agree) >= 2 else []
        self.at = [self.at[k] for k in best[:KEEP]]
        self.last = None
        return True

    def _camera(self, a):
        """From the character to the camera, if this copy has one behind it."""
        d = self.mem.read(a, 24)
        if d is None:
            return None
        v = d.view(np.float32).astype(float)
        c = v[[3, 5]] - v[[0, 2]]
        return c if np.isfinite(c).all() else None

    def find_camera(self, yaw, keep_going=lambda: None):
        """Search for copies with the camera behind them, knowing roughly which way it looks. Returns how many."""
        found = []
        with np.errstate(all="ignore"):
            for base, size in self.mem._blocks():
                keep_going()
                p = self.read()            # we may be walking meanwhile
                d = self.mem.read(base, size)
                if p is None:
                    return 0
                if d is None:
                    continue
                v = d[:size // 4 * 4].view(np.float32)
                i = np.flatnonzero(np.abs(v[:-5] - p[0]) < .5)
                i = i[np.abs(v[i + 2] - p[1]) < .5]
                cx, cz = v[i + 3] - v[i], v[i + 5] - v[i + 2]
                r = np.hypot(cx, cz)
                off = np.arctan2(cz, -cx) + math.pi / 2 - yaw
                i = i[(r > 1.5) & (r < 15) & (np.cos(off) > .95)]          # within 18 degrees
                found += [(base + int(k) * 4, float(v[k + 3] - v[k]), float(v[k + 5] - v[k + 2])) for k in i]
        if len(found) > 1:
            c = np.array([(x, z) for _, x, z in found])
            agree = [(np.abs(c - x).max(1) < .1).sum() for x in c]
            self.reach = np.hypot(*c[int(np.argmax(agree))])
            self.cams = [f[0] for f, x in zip(found, c) if np.abs(x - c[int(np.argmax(agree))]).max() < .1] if max(agree) > 1 else []
        return len(self.cams)

    def yaw(self):
        """The camera's direction: radians to add to a joystick direction to get one on the map. None if unknown."""
        if self.last is None:
            return None
        # a copy that isn't updated any more shows the camera where it was, so further and further from us
        out = []
        for a in self.cams:
            d = self.mem.read(a, 12)
            c = self._camera(a)
            if d is not None and c is not None and .4 < np.hypot(*c) / self.reach < 1.1 and (
                    np.abs(d.view(np.float32)[[0, 2]] - self.last[1]).max() < 2):      # still ours
                out.append(c / np.hypot(*c))
        if not out:
            self.cams = []                 # all gone: look again some time
            return None
        c = np.median(out, 0)
        if np.hypot(*c) < .9:
            return None
        return (math.atan2(c[1], -c[0]) + math.pi / 2 + math.pi) % (2 * math.pi) - math.pi

    def read(self):
        """(x, z), or None when the copies are gone (game restarted, another map...)."""
        if not self.at:
            return None
        v = self._all()
        good = np.isfinite(v).all(1)
        v[~good] = 1e9
        # copies get reused for other things now and then: go with the biggest group that agrees, near where we were
        near = good.copy()
        if self.last is not None:
            near &= np.abs(v - self.last[1]).max(1) < 3 + 6 * (time.time() - self.last[0])
        if near.sum() < 2:                 # did the game put us somewhere else? Then most of them say so
            near = good
            need = max(3, .6 * len(self.at))
        else:
            need = 2
        votes = np.array([((np.abs(v - x).max(1) < .6) & near).sum() if n else 0 for x, n in zip(v, near)])
        if votes.max() < need:
            self.at = []
            return None
        group = np.abs(v - v[votes.argmax()]).max(1) < .6
        p = np.median(v[group], 0)
        if not group.all():
            self.at = [a for a, g in zip(self.at, group) if g]
        self.last = time.time(), p
        return p

"""Reads where the character is straight from LDPlayer's memory. Read-only.

The game keeps about 70 live copies of the position, as three floats (x, height, z). Rather than relying
on where they are, which changes with every restart or update, we look for the position the map shows,
walk a little, and keep the copies that moved along. They agree to about 0.1 units.
"""
import numpy as np

KEEP = 12                                  # copies to watch


class PosMemory:
    def __init__(self, ring):
        self.mem, self.at = ring, []       # RingMemory does the reading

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
                out[k] = d.view(np.float32)[[0, 2]]
        return out

    def sample(self):
        """One reading of every candidate, for confirm()."""
        return self._all()

    def confirm(self, samples):
        """Given readings taken while walking, keep the copies that moved together. True if it worked."""
        v = np.array(samples)                                  # time, candidate, (x, z)
        with np.errstate(all="ignore"):
            moved = np.hypot(*(v[-1] - v[0]).T)
            ok = np.isfinite(v).all((0, 2)) & (moved > 2) & (moved < 8)
        if ok.sum() < 3:
            return False
        path = np.median(v[:, ok], 1)
        err = np.where(ok, np.abs(v - path[:, None]).max(2).mean(0), np.inf)
        best = [k for k in np.argsort(err)[:KEEP] if err[k] < .1]
        if len(best) < 3:
            return False
        self.at = [self.at[k] for k in best]
        return True

    def read(self):
        """(x, z), or None when the copies are gone (game restarted, another map...)."""
        if not self.at:
            return None
        v = self._all()
        good = np.isfinite(v).all(1)
        if good.any():
            mid = np.median(v[good], 0)
            good &= np.abs(v - mid).max(1) < .6                # others have been reused for something else
        if good.sum() < 2 or good.sum() * 2 <= len(self.at):
            self.at = []
            return None
        if not good.all():
            self.at = [a for a, g in zip(self.at, good) if g]
        return np.median(v[good], 0)

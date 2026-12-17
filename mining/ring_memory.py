"""Reads the signal level (0 none, 1 yellow, 2 blue, 3 red) straight from LDPlayer's memory.

Read-only. The value lives in a small object whose address changes when the game restarts, so it is
found again by the layout of that object and of the one in front of it (see _matches). If a game
update changes the layout, find() returns False and auto_mine.py stops with a message;
memory_scan/ring.py is the tool that found the value and can find it again.
"""
import ctypes
from ctypes import wintypes as wt

import numpy as np

VALUE = 0x2C                               # signal level, from the start of the object
BEFORE = 0x60                              # how much in front of the object the signature needs

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.OpenProcess.restype = wt.HANDLE
k32.CloseHandle.argtypes = [wt.HANDLE]


class Region(ctypes.Structure):
    _fields_ = [("base", ctypes.c_uint64), ("alloc", ctypes.c_uint64), ("alloc_prot", wt.DWORD), ("pad1", wt.DWORD),
                ("size", ctypes.c_uint64), ("state", wt.DWORD), ("prot", wt.DWORD), ("type", wt.DWORD), ("pad2", wt.DWORD)]


k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_uint64, ctypes.POINTER(Region), ctypes.c_size_t]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_size_t,
                                  ctypes.POINTER(ctypes.c_size_t)]


class RingMemory:
    def __init__(self, pid):
        self.heads = {}                    # address -> first 8 bytes, to notice when it is gone
        self.matches = 0
        self.handle = k32.OpenProcess(0x0410, False, pid)      # query + read, never write

    def read(self, addr, n):
        buf = np.empty(n, np.uint8)
        got = ctypes.c_size_t()
        ok = k32.ReadProcessMemory(self.handle, addr, buf.ctypes.data, n, ctypes.byref(got))
        return buf if ok and got.value == n else None

    def _blocks(self):
        """The VM's RAM is mapped as about 2000 blocks of 2 MB."""
        a, r = 0, Region()
        while k32.VirtualQueryEx(self.handle, a, ctypes.byref(r), ctypes.sizeof(r)):
            if r.state == 0x1000 and r.prot & 0xCC and not r.prot & 0x100 and 2 ** 20 <= r.size <= 2 ** 23:
                yield r.base, r.size
            a = r.base + r.size

    @staticmethod
    def _matches(v):
        """Indexes (in 8-byte words) in v where the ring object starts."""
        pre = BEFORE // 8
        n = len(v) - pre - 8
        at = lambda off: v[pre + off // 8:pre + off // 8 + n]
        pointer = lambda x: (x >> np.uint64(32) >= 0x7000) & (x >> np.uint64(32) <= 0x7FFF) & (x & np.uint64(7) == 0)
        high, low = np.uint64(32), np.uint64(0xFFFFFFFF)
        ok = (at(-0x10) == 0x4120000000000000) & (at(-0x50) == 0x3F800000)      # 10.0 and 1.0 in the one before
        ok &= pointer(at(-0x58)) & pointer(at(0)) & (at(8) == 0) & pointer(at(0x18)) & (at(0x20) & low == 0)
        ok &= (at(0x28) & low == 0) & (at(0x28) >> high <= 3)
        # (0x24 can hold anything: it was 0 in two windows and a leftover number in a third)
        # (0x30 is the pulse timer: it runs whenever there is a signal)
        return np.flatnonzero(ok) + pre

    def find(self, keep_going=lambda: None):
        self.heads = {}
        if not self.handle:
            return False
        found = []
        for base, size in self._blocks():
            keep_going()
            d = self.read(base, size)
            if d is not None:
                found += [base + int(i) * 8 for i in self._matches(d[:size // 8 * 8].view(np.uint64))]
        self.matches = len(found)
        if not 1 <= len(found) <= 4:
            return False
        # sometimes there is an idle look-alike that always says 0: watch them all until one has a signal
        self.heads = {a: self.read(a, 8) for a in found}
        self.heads = {a: h.tobytes() for a, h in self.heads.items() if h is not None}
        return bool(self.heads)

    def signal(self):
        """0-3, or None once the object is gone (game restarted, shovel changed...)."""
        seen = {}
        for a, head in self.heads.items():
            d = self.read(a, VALUE + 4)
            if d is not None and d[:8].tobytes() == head:
                v = int(d[VALUE:].view(np.int32)[0])
                if 0 <= v <= 3:
                    seen[a] = v
        if not seen:
            self.heads = {}
            return None
        best = max(seen, key=seen.get)
        if seen[best] and len(self.heads) > 1:     # this is the one
            self.heads = {best: self.heads[best]}
        return seen[best]

    def close(self):
        if self.handle:
            k32.CloseHandle(self.handle)
            self.handle, self.heads = None, {}

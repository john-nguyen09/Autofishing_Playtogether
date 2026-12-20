"""Finds and reads our own character's fishing object in LDPlayer's memory. Read-only.

Deliberately shares no code with mining/, so a change to one bot can't break the other.
"""
import ctypes
from ctypes import wintypes as wt

import numpy as np

# How every character's fishing object starts
FISHING_START = bytes.fromhex('abaaaa3ecdcc4c3ecdcccc3d0000a040ffff0000')
# The dig signal object (which exists with the rod out too) sits right behind our own character's
# fishing object and nobody else's, so it tells our character from everybody else's.
FISHING_BEFORE_SIGNAL = 0x4B4
BEFORE = 0x60                              # how much in front of the signal object the search looks at

k32 = ctypes.WinDLL('kernel32', use_last_error=True)


class Region(ctypes.Structure):
    _fields_ = [('base', ctypes.c_uint64), ('alloc', ctypes.c_uint64), ('alloc_prot', wt.DWORD), ('pad1', wt.DWORD),
                ('size', ctypes.c_uint64), ('state', wt.DWORD), ('prot', wt.DWORD), ('type', wt.DWORD), ('pad2', wt.DWORD)]


k32.OpenProcess.restype = wt.HANDLE
k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_uint64, ctypes.POINTER(Region), ctypes.c_size_t]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_size_t,
                                  ctypes.POINTER(ctypes.c_size_t)]


class FishingMemory:
    def __init__(self, pid):
        self.heads = {}                    # start of each fishing object found -> its signal object's first bytes
        self.matches = 0
        self.handle = k32.OpenProcess(0x0410, False, pid)      # query + read, never write

    def read(self, addr, n):
        buf = np.empty(n, np.uint8)
        got = ctypes.c_size_t()
        ok = k32.ReadProcessMemory(self.handle, addr, buf.ctypes.data, n, ctypes.byref(got))
        return buf if ok and got.value == n else None

    def blocks(self):
        """The VM's RAM is mapped as about 2000 blocks of 2 MB."""
        a, r = 0, Region()
        while k32.VirtualQueryEx(self.handle, a, ctypes.byref(r), ctypes.sizeof(r)):
            if r.state == 0x1000 and r.prot & 0xCC and not r.prot & 0x100 and 2 ** 20 <= r.size <= 2 ** 23:
                yield r.base, r.size
            a = r.base + r.size

    @staticmethod
    def _signals(v):
        """Indexes (in 8-byte words) in v where a signal object starts."""
        pre = BEFORE // 8
        n = len(v) - pre - 8
        at = lambda off: v[pre + off // 8:pre + off // 8 + n]
        pointer = lambda x: (x >> np.uint64(32) >= 0x7000) & (x >> np.uint64(32) <= 0x7FFF) & (x & np.uint64(7) == 0)
        high, low = np.uint64(32), np.uint64(0xFFFFFFFF)
        ok = (at(-0x10) == 0x4120000000000000) & (at(-0x50) == 0x3F800000)      # 10.0 and 1.0 in the one before
        ok &= pointer(at(-0x58)) & pointer(at(0)) & (at(8) == 0) & pointer(at(0x18))
        ok &= at(0x20) & low == 0          # only this half: the float at 0x24 is 0 at first but not later on
        ok &= (at(0x28) & low == 0) & (at(0x28) >> high <= 3)
        return np.flatnonzero(ok) + pre

    def find(self):
        """Start of every fishing object that looks like our character's. Usually one, but a copy left
        behind by the game (or someone else's) can pass the check too: the caller has to choose."""
        self.heads = {}
        if not self.handle:
            return []
        found = []
        for base, size in self.blocks():
            data = self.read(base, size)
            if data is None:
                continue
            for i in self._signals(data[:size // 8 * 8].view(np.uint64)):
                addr = base + int(i) * 8 - FISHING_BEFORE_SIGNAL
                start = self.read(addr, len(FISHING_START))
                if start is not None and start.tobytes() == FISHING_START:
                    found.append((addr, data[i * 8:i * 8 + 8].tobytes()))
        self.matches = len(found)
        self.heads = dict(found)
        return [addr for addr, _ in found]

    def alive(self, addr):
        """False once the object at addr is gone (game restarted, moved to another map...)."""
        if addr not in self.heads:
            return False
        start = self.read(addr, len(FISHING_START))
        head = self.read(addr + FISHING_BEFORE_SIGNAL, 8)
        return start is not None and head is not None \
            and start.tobytes() == FISHING_START and head.tobytes() == self.heads[addr]

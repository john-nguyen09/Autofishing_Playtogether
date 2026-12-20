"""Capture and clicks for the fishing bot.

Pictures come from LDPlayer's own library as the 960x540 game screen, without the title bar or side bar,
so the window size and the monitor make no difference. Memory is only ever read, never written.
"""
import ctypes
import json
import os
import subprocess
import threading
import time

import cv2
import numpy as np
import pymem
import win32api
import win32con
import win32gui
import win32process

from fishing_memory import FishingMemory
from windowcapture import WindowCapture

GAME_W, GAME_H = 960, 540
# The sprites were cut from a 1247 px wide window, where the game itself was 1208 px wide
SPRITE_RATIO = GAME_W / 1208

# baloAddr is this far into our character's fishing object; the rest are from baloAddr
BALO = 460
OFFSET_STATE, OFFSET_ITEM_ID, OFFSET_ITEM_SIZE = 324, 368, 372
# More look-alikes than this means the search went wrong, not that one of them is ours
MAX_CANDIDATES = 6
GRADES_FILE = os.path.join('assets', 'fish-grades.json')
GRADE_NAMES = {1: 'white', 2: 'green', 3: 'blue', 4: 'purple'}      # 5 is rarer still


class GameCapture(WindowCapture):
    def __init__(self, windowName, headlessPID=None, messageQueue=None, fishingVariables=None):
        super().__init__(windowName, headlessPID, noMem=True,
                         messageQueue=messageQueue, fishingVariables=fishingVariables)
        self.ratio = SPRITE_RATIO
        self.w, self.h = GAME_W, GAME_H
        self._lock = threading.Lock()
        self._openCapture()
        with open(GRADES_FILE) as f:
            self.grades = {int(k): v for k, v in json.load(f).items()}
        self.pm = pymem.Pymem()
        self.pm.open_process_from_id(self.headlessPID)
        self.memory = FishingMemory(self.headlessPID)
        self.baloAddresses = []
        self._lastStates, self._moved = {}, set()
        locked = self.fishingVariables.get('locked_address')
        if locked is not None:
            self.baloAddr = locked
            self.lockedBaloAddr = True
            self.log(f"Using locked address: {format(locked, 'x')}")
        else:
            self.readMemoryTilDeath()

    # ---- picture and clicks ---------------------------------------------
    def _openCapture(self):
        """Ask LDPlayer which instance this window is, then start its screen capture."""
        playerPID = win32process.GetWindowThreadProcessId(self.hwnd)[1]
        handle = win32api.OpenProcess(
            win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, playerPID)
        folder = os.path.dirname(win32process.GetModuleFileNameEx(handle, 0))
        win32api.CloseHandle(handle)

        out = subprocess.run([os.path.join(folder, 'ldconsole.exe'), 'list2'],
                             stdout=subprocess.PIPE, creationflags=0x08000000).stdout
        rows = [line.split(',') for line in out.decode('utf8', 'ignore').splitlines()]
        row = next((r for r in rows if len(r) > 8 and r[5] == str(playerPID)), None)
        if row is None:
            raise Exception(f'LDPlayer does not list the window {self.windowName}')
        self.hwndChild = int(row[3])
        # LDPlayer's own answer, not the start order (see ProcessManager): with several instances open the
        # start order can point at another instance's game
        listedPID = int(row[6])
        if self.headlessPID not in (None, listedPID):
            self.log(f'Note: the start order says process {self.headlessPID}, LDPlayer says {listedPID}: '
                     f'reading {listedPID}')
        self.headlessPID = listedPID
        self.gameSize = int(row[7]), int(row[8])

        lib = ctypes.WinDLL(os.path.join(folder, 'ldopengl64.dll'))
        lib.CreateScreenShotInstance.restype = ctypes.c_void_p
        lib.CreateScreenShotInstance.argtypes = [ctypes.c_uint, ctypes.c_uint]
        self._shooter = lib.CreateScreenShotInstance(int(row[0]), playerPID)
        if not self._shooter:
            raise Exception("LDPlayer's screen capture did not start")
        pointers = ctypes.POINTER(ctypes.c_void_p)
        table = ctypes.cast(ctypes.cast(self._shooter, pointers)[0], pointers)
        self._shoot = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(table[1])

    def capture(self):
        width, height = self.gameSize
        for _ in range(10):
            with self._lock:
                data = self._shoot(self._shooter)
                if data:
                    raw = np.ctypeslib.as_array(
                        ctypes.cast(data, ctypes.POINTER(ctypes.c_uint8)), (height, width, 3))
                    img = cv2.cvtColor(raw[::-1], cv2.COLOR_BGR2BGRA)       # rows come bottom-up
                    break
            time.sleep(0.2)
        else:
            raise Exception('No picture from LDPlayer (was it closed?)')
        if self.gameSize != (GAME_W, GAME_H):
            img = cv2.resize(img, (GAME_W, GAME_H), interpolation=cv2.INTER_AREA)
        self.frame.setMatrix(img, width=GAME_W, height=GAME_H)
        return self.frame

    def leftClick(self, pos):
        """Click at a position in the 960x540 picture."""
        _, _, right, bottom = win32gui.GetClientRect(self.hwndChild)
        where = win32api.MAKELONG(int(pos[0] * right / GAME_W), int(pos[1] * bottom / GAME_H))
        win32gui.PostMessage(self.hwndChild, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0)
        win32gui.PostMessage(self.hwndChild, win32con.WM_MOUSEMOVE, 0, where)
        time.sleep(0.030)
        win32gui.PostMessage(self.hwndChild, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, where)
        time.sleep(0.060)
        win32gui.PostMessage(self.hwndChild, win32con.WM_LBUTTONUP, win32con.MK_LBUTTON, where)

    # ---- memory ---------------------------------------------------------
    # Usually one fishing object passes the check, but a copy the game left behind (or someone else's)
    # can too. Then all of them are kept, and the one that reacts to our rod wins: a candidate whose state
    # changes beats one that never does, and after our cast the ones that aren't fishing are dropped.
    def readMemoryTilDeath(self):
        self.log("Looking for our character in LDPlayer's memory (about 20 s)...")
        while True:
            found = self.memory.find()
            if 1 <= len(found) <= MAX_CANDIDATES:
                break
            self.log(f'Not found ({len(found)} matches). Hold the rod, trying again...')
            time.sleep(2)
        self.baloAddresses = [addr + BALO for addr in found]
        self.baloAddr = self.baloAddresses[0]
        self._lastStates, self._moved = {}, set()
        if len(found) == 1:
            self.log(f'Found our character: {format(self.baloAddr, "x")}')
        else:
            self.log(f'Found {len(found)} possible characters '
                     f'({", ".join(format(a, "x") for a in self.baloAddresses)}), '
                     f'keeping the one that reacts to our rod')

    def _state(self, addr):
        data = self.memory.read(addr + OFFSET_STATE, 4)
        return None if data is None else int(data.view(np.int32)[0])

    def _drop(self, addr, why):
        self.baloAddresses.remove(addr)
        self.log(f'Dropping {format(addr, "x")} ({why}), {len(self.baloAddresses)} left')
        if addr == self.baloAddr and self.baloAddresses:
            self.baloAddr = self.baloAddresses[0]

    def getFishingState(self):
        if self.lockedBaloAddr:
            return self._state(self.baloAddr)
        for addr in list(self.baloAddresses):
            if not self.memory.alive(addr - BALO):          # game restarted or moved to another map
                self._drop(addr, 'gone from memory')
        if not self.baloAddresses:
            self.log('Our character moved in memory')
            self.readMemoryTilDeath()
        if len(self.baloAddresses) > 1:
            for addr in self.baloAddresses:
                state = self._state(addr)
                if addr in self._lastStates and state != self._lastStates[addr]:
                    self._moved.add(addr)
                self._lastStates[addr] = state
            if self.baloAddr not in self._moved:
                moving = [a for a in self.baloAddresses if a in self._moved]
                if moving:
                    self.log(f'Switching to {format(moving[0], "x")}: its state changes, '
                             f'{format(self.baloAddr, "x")} never did')
                    self.baloAddr = moving[0]
        return self._state(self.baloAddr)

    def adjustBaloAddr(self, expectedStates):
        """Called right after our cast: keep only the candidates that are fishing."""
        if self.lockedBaloAddr or len(self.baloAddresses) < 2:
            return
        states = {addr: self._state(addr) for addr in self.baloAddresses}
        self.log('After casting: ' + ', '.join(f'{format(a, "x")}={s}' for a, s in states.items()))
        fishing = [addr for addr in self.baloAddresses if states[addr] in expectedStates]
        if not fishing:
            self.log('None of them is fishing, keeping them all')
            return
        for addr in list(self.baloAddresses):
            if addr not in fishing:
                self._drop(addr, f'state {states[addr]} after our cast')
        if self.baloAddr not in fishing:
            self.baloAddr = fishing[0]
        if len(self.baloAddresses) == 1:
            self.log(f'Found our character: {format(self.baloAddr, "x")}')

    def onFailedReel(self):
        """Several casts and nothing happened: if there are other candidates, this one isn't ours."""
        if not self.lockedBaloAddr and len(self.baloAddresses) > 1 and self.baloAddr in self.baloAddresses:
            self._drop(self.baloAddr, 'nothing happened after several casts')

    def getCaughtFish(self):
        """(id, size in cm, colour) of the last catch. The colour is None if the fish is unknown."""
        try:
            itemId = self.pm.read_int(self.baloAddr + OFFSET_ITEM_ID)
            size = self.pm.read_int(self.baloAddr + OFFSET_ITEM_SIZE)
        except pymem.exception.PymemError as e:
            self.log(f'Could not read the catch from memory: {e}')
            return None, None, None
        return itemId, size, GRADE_NAMES.get(self.grades.get(itemId))

    @staticmethod
    def findAndInit(messageQueue=None):
        return WindowCapture.findAndInit(messageQueue, GameCapture)

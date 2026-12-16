"""Capture and memory reading for the fishing bot.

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
import win32api
import win32con
import win32gui
import win32process

from mining.ring_memory import RingMemory
from windowcapture import WindowCapture

GAME_W, GAME_H = 960, 540
# The sprites were cut from a 1247 px wide window, where the game itself was 1208 px wide
SPRITE_RATIO = GAME_W / 1208

# Offsets from the start of our character's fishing object. The dig signal object (which exists with the
# rod out too) sits right behind it and is unique, so it tells our character from everybody else's.
FISHING_BEFORE_SIGNAL = 0x4B4
BALO, STATE, ITEM_ID, ITEM_SIZE = 460, 784, 828, 832

GRADES_FILE = os.path.join('assets', 'fish-grades.json')
GRADE_NAMES = {1: 'white', 2: 'green', 3: 'blue', 4: 'purple'}      # 5 is rarer still
KNOWN_FISH = (33000015, 17, 1, 1, 6)       # a row of the game's item table, used to find the others


class GameCapture(WindowCapture):
    def __init__(self, windowName, headlessPID=None, messageQueue=None, fishingVariables=None):
        super().__init__(windowName, headlessPID, noMem=True,
                         messageQueue=messageQueue, fishingVariables=fishingVariables)
        self.ratio = SPRITE_RATIO
        self.w, self.h = GAME_W, GAME_H
        self._lock = threading.Lock()
        self._openCapture()
        self.baloAddr = None
        self.memory = RingMemory(self.headlessPID)
        self.readMemoryTilDeath()
        self.grades = self._loadGrades()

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
        self.headlessPID = int(row[6])      # exact, instead of guessing from the start order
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
    def readMemoryTilDeath(self):
        self.log("Looking for our character in LDPlayer's memory (about 20 s)...")
        while not self.memory.find():
            self.log(f'Not found ({self.memory.matches} matches). Hold the rod, trying again...')
            time.sleep(2)
        self.fishing = self.memory.addr - FISHING_BEFORE_SIGNAL
        self.baloAddr = self.fishing + BALO
        self.log(f'Found our character: {format(self.baloAddr, "x")}')

    def _readInt(self, offset):
        if self.memory.signal() is None:    # game restarted or moved to another map
            self.log('Our character moved in memory')
            self.readMemoryTilDeath()
        data = self.memory.read(self.fishing + offset, 4)
        return None if data is None else int(data.view(np.int32)[0])

    def getFishingState(self):
        return self._readInt(STATE)

    def getCaughtItem(self):
        """(id, size in cm) of the last catch. Only up to date while its card is open."""
        return self._readInt(ITEM_ID), self._readInt(ITEM_SIZE)

    def adjustBaloAddr(self, expectedStates):
        pass                                # there is only one candidate, so nothing to choose from

    def onFailedReel(self):
        pass

    def _loadGrades(self):
        """Grade of every fish: the saved list, plus whatever the running game's item table has."""
        with open(GRADES_FILE) as f:
            grades = {int(k): v for k, v in json.load(f).items()}
        saved = len(grades)
        kind, blocks = None, list(self.memory._blocks())
        for base, size in blocks:
            data = self.memory.read(base, size)
            if data is None:
                continue
            v = data[:size // 4 * 4].view(np.int32)
            for i in np.flatnonzero(v[4:-4] == KNOWN_FISH[0]) + 4:
                if tuple(v[i:i + 5]) == KNOWN_FISH and v[i - 2] == v[i - 1] == 0:
                    kind = v[i - 4:i - 2].copy().view(np.uint64)[0]
            if kind is not None:
                break
        if kind is not None:
            for base, size in blocks:
                data = self.memory.read(base, size)
                if data is None:
                    continue
                v = data[:size // 4 * 4].view(np.int32)
                for i in np.flatnonzero(data[:size // 8 * 8].view(np.uint64) == kind) * 2 + 4:
                    if i + 3 < len(v) and v[i - 2] == v[i - 1] == 0 and 33000000 <= v[i] < 33100000 \
                            and 0 <= v[i + 3] <= 9:
                        grades[int(v[i])] = int(v[i + 3])
        self.log(f'Fish list: {len(grades)} ({len(grades) - saved} new from the game)'
                 if kind is not None else f'Fish list: {saved} saved (not found in the game)')
        return grades

    @staticmethod
    def findAndInit(messageQueue=None):
        return WindowCapture.findAndInit(messageQueue, GameCapture)

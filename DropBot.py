import cv2
import numpy as np
from windowcapture import WindowCapture
from vision import Vision
import traceback
import tkinter as tk
from functools import partial
from pynput import keyboard
from threading import Lock, Thread
from queue import Queue
from ProcessManager import ProcessManager
import time
import utils


class WindowThread(Thread):
    VK_CODES = {
        'k': 0x4B,
        '5': 0x35,
        '6': 0x36,
        '7': 0x37,
        'p': 0x50,
        'enter': 0x0D,
        'space': 0x20,
    }

    def __init__(self, window, windowObj):
        super().__init__()
        self.rng = np.random.default_rng(seed=6994420)
        self.window = window
        self.winCap = windowObj['winCap']
        self.vision = windowObj['vision']
        self.commandQueue = windowObj['commandQueue']
        self.isRunning = True

        self.waitFuncs = {
            '2s': lambda: self.rng.integers(low=3100, high=3200, size=1)[0],
            '100-150': lambda: self.rng.integers(low=200, high=250, size=1)[0],
        }

    def run(self):
        while self.isRunning:
            self.perform_567_sequence()
            self.wait('2s')

    def press_key(self, key_char):
        """Presses a key using its character representation."""
        vk_code = self.VK_CODES.get(key_char.lower())
        if vk_code:
            print(f"Pressing key: '{key_char}' (VK Code: {hex(vk_code)})")
            # Assuming the press method is on the winCap object, as per your example
            self.winCap.press(vk_code)
        else:
            print(f"Error: VK code for key '{key_char}' not found.")

    def perform_567_sequence(self):
        """Presses 5, waits, presses 6, waits, presses 7 using the helper."""
        keys_to_press = ['5', '6', '7']

        for key in keys_to_press:
            self.press_key(key)
            self.wait('100-150')

    def stop(self):
        self.isRunning = False

    def wait(self, duration):
        sleep_time = self.waitFuncs[duration]() / 1000.0
        end = time.time() + sleep_time
        while self.isRunning and time.time() < end:
            time.sleep(0.02)


class Autokey:
    def __init__(self):
        self.allWindows = dict()
        self.isPaused = False
        self.isAltPressed = False
        self.isFPressed = False
        self.lock = Lock()
        self.commandQueue = Queue()

        self.listener = keyboard.Listener(
            on_press=self.onPress,
            on_release=self.onRelease
        )
        self.listener.start()

        processManager = ProcessManager()
        allWindows = processManager.windows
        for idx, window in enumerate(allWindows):
            winCap = WindowCapture(
                window['name'], processManager.headlessProcesses[idx]['pid'], noMem=True)
            self.allWindows[window['name']] = {
                'winCap': winCap,
                'vision': Vision(winCap=winCap, id=window['name']),
                'thread': None,
                'commandQueue': self.commandQueue,
            }
            winCap.capture()  # To calculate rect

    def onPress(self, key):
        try:
            if key == keyboard.Key.alt_l:
                self.isAltPressed = True
            elif hasattr(key, 'char') and key.char.lower() == 'f' and self.isAltPressed:
                self.isFPressed = True
            elif hasattr(key, 'char') and key.char in '123' and self.isAltPressed and self.isFPressed:
                self.toggleCheckbox(int(key.char) - 1)
        except AttributeError:
            pass

    def onRelease(self, key):
        if key == keyboard.Key.alt:
            self.isAltPressed = False
        elif hasattr(key, 'char') and key.char.lower() == 'f':
            self.isFPressed = False

    def toggleCheckbox(self, index):
        with self.lock:
            if 0 <= index < len(self.allWindows):
                window = list(self.allWindows.keys())[index]
                obj = self.allWindows[window]
                # Toggle the checkbox value
                obj['active'].set(1 - obj['active'].get())
                self.checkbox(window, obj)

    def startLoop(self):
        mainWindow = tk.Tk()
        mainWindow.geometry("200x130")
        mainWindow.title("Autokey Control")

        def checkQueue():
            while not self.commandQueue.empty():
                command = self.commandQueue.get()
                if command['action'] == "threadStop":
                    obj = self.allWindows[command['window']]
                    obj['active'].set(0)
                    self.checkbox(window, obj)
            mainWindow.after(100, checkQueue)  # Check every 100ms

        checkQueue()

        for i, (window, obj) in enumerate(self.allWindows.items()):
            obj['active'] = tk.IntVar(mainWindow)
            tk.Checkbutton(mainWindow, text=f"{window} (Alt+F+{i+1})",
                           variable=obj['active'],
                           command=partial(self.checkbox, window, obj)).grid(
                row=i, sticky=tk.W)

        mainWindow.mainloop()

    def checkbox(self, window, winObj):
        value = winObj['active'].get()

        if value == 1:
            if winObj['thread'] is None or not winObj['thread'].is_alive():
                winObj['thread'] = WindowThread(window, winObj)
                winObj['thread'].start()
        else:
            if winObj['thread'] is not None:
                winObj['thread'].stop()  # signal only — no join, GUI never blocks
                winObj['thread'] = None

    def cleanup(self):
        for window, obj in self.allWindows.items():
            if obj['thread'] is not None and obj['thread'].is_alive():
                obj['thread'].stop()
                obj['thread'].join()

        self.listener.stop()


def main():
    bot = Autokey()
    activeThreads = []

    try:
        for thread in activeThreads:
            thread.start()

        bot.startLoop()
    except Exception as e:
        print(e)
        print(traceback.format_exc())

        for thread in activeThreads:
            thread.stop()
    finally:
        bot.cleanup()


if __name__ == '__main__':
    main()

"""Window for auto_mine.py: start/stop, live stats, a map of where the treasure may be, and rewards.

Standalone: uses only files in this folder, none of the fishing scripts.
    python mine_gui.py
"""
import argparse
import base64
import os
import queue
import threading
import time
import tkinter as tk
import traceback
from tkinter import scrolledtext, ttk

import cv2
import numpy as np

import auto_mine as am

SIGNAL = {"R": ("RED - dig!", "#e53935"), "B": ("Blue - close", "#1e88e5"), "Y": ("Yellow - weak", "#f9a825"),
          ".": ("None", "#757575"), "X": ("Outside area", "#757575"), "-": ("-", "#757575")}
SCALE = 2


def to_photo(img):
    return tk.PhotoImage(data=base64.b64encode(cv2.imencode(".png", img)[1].tobytes()))


class App:
    def __init__(self, root):
        self.root = root
        root.title("Auto Mining")
        root.resizable(False, False)
        self.lines = queue.Queue()
        am.log_listeners.append(self.lines.put)
        self.thread = self.emu = self.miner = None
        self.started = self.ended = None
        self.shown_reward = None

        top = ttk.Frame(root, padding=8)
        top.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(top, text="Window").pack(side="left")
        self.window = ttk.Combobox(top, width=18, state="readonly")
        self.window.pack(side="left", padx=4)
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="left")
        ttk.Label(top, text="Stop after rewards (0 = never)").pack(side="left", padx=(12, 4))
        self.limit = ttk.Spinbox(top, from_=0, to=999, width=5)
        self.limit.set(0)
        self.limit.pack(side="left")
        self.repair = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="Repair shovel (4000 cash)", variable=self.repair).pack(side="left", padx=(12, 0))
        self.button = ttk.Button(top, text="Start", command=self.toggle)
        self.button.pack(side="left", padx=12)

        stats = ttk.LabelFrame(root, text="Stats", padding=8)
        stats.grid(row=1, column=0, sticky="nsew", padx=8)
        self.values = {}
        for i, name in enumerate(("Status", "Signal", "Running time", "Rewards", "Rewards / hour", "Shovel uses", "Repairs",
                                  "Wrong spots", "Grades")):
            ttk.Label(stats, text=name).grid(row=i, column=0, sticky="w", pady=1)
            v = tk.Label(stats, text="-", font=("Segoe UI", 10, "bold"), width=30, anchor="w", justify="left", wraplength=240)
            v.grid(row=i, column=1, sticky="w", padx=8)
            self.values[name] = v
        self.values["Status"]["text"] = "Stopped"
        self.reward = tk.Label(stats, text="Last reward appears here", fg="#757575")
        self.reward.grid(row=9, column=0, columnspan=2, pady=(8, 0))

        box = ttk.LabelFrame(root, text="Search map (brighter = more likely)", padding=8)
        box.grid(row=1, column=1, sticky="nsew", padx=(0, 8))
        x0, y0, x1, y1 = am.ZONE
        self.org = (x0 - 12, y0 - 12)
        self.canvas = tk.Canvas(box, width=(x1 - x0 + 25) * SCALE, height=(y1 - y0 + 25) * SCALE, bg="#222")
        self.canvas.pack()

        self.text = scrolledtext.ScrolledText(root, width=92, height=11, state="disabled", font=("Consolas", 9))
        self.text.grid(row=2, column=0, columnspan=2, padx=8, pady=8)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        self.tick()

    def refresh(self):
        try:
            found = am.list_instances()
        except OSError as e:
            self.lines.put("Can't list LDPlayer windows: %s" % e)
            found = []
        self.window["values"] = ["%d: %s" % x for x in found]
        names = [i for i, _ in found]
        if found and not self.window.get():
            self.window.current(names.index(2) if 2 in names else 0)

    def toggle(self):
        if self.thread and self.thread.is_alive():
            if self.emu:
                self.emu.cancelled = True
            self.values["Status"]["text"] = "Stopping..."
            return
        if not self.window.get():
            self.lines.put("No running LDPlayer window selected")
            return
        try:
            limit = max(0, int(self.limit.get()))
        except ValueError:
            self.lines.put("'Stop after rewards' must be a number")
            return
        self.emu = self.miner = None
        self.started, self.ended = time.time(), None
        self.values["Status"]["text"] = "Running"
        self.thread = threading.Thread(target=self.work, args=(int(self.window.get().split(":")[0]), limit,
                                                                  not self.repair.get()), daemon=True)
        self.thread.start()

    def work(self, index, limit, no_repair):
        try:
            self.emu = am.Emulator(index)
            self.miner = am.Miner(self.emu, argparse.Namespace(max_rewards=limit, dry_run=False, digs_per_spot=6,
                                                                   no_repair=no_repair))
            self.miner.run()
            am.log("finished")
        except am.Stop as e:
            am.log("STOPPED:", e)
        except Exception:
            am.log("ERROR\n" + traceback.format_exc())
        finally:
            if self.emu:
                self.emu.release()
            self.ended = time.time()

    def tick(self):
        new = []
        while not self.lines.empty():
            new.append(self.lines.get())
        if new:
            self.text["state"] = "normal"
            self.text.insert("end", "\n".join(new) + "\n")
            self.text.delete("1.0", "end-1000l")
            self.text["state"] = "disabled"
            self.text.see("end")
        running = bool(self.thread and self.thread.is_alive())
        self.button["text"] = "Stop" if running else "Start"
        if self.started and not running:
            self.values["Status"]["text"] = "Stopped"
        if self.miner:
            self.show(self.miner)
        self.root.after(300, self.tick)

    def show(self, m):
        s = m.state
        secs = (self.ended or time.time()) - self.started
        name, colour = SIGNAL[s["signal"]]
        self.values["Signal"].config(text=name, fg=colour)
        self.values["Running time"]["text"] = "%d:%02d:%02d" % (secs // 3600, secs % 3600 // 60, secs % 60)
        self.values["Rewards"]["text"] = s["rewards"]
        self.values["Rewards / hour"]["text"] = "%.1f" % (s["rewards"] * 3600 / secs) if secs > 60 else "-"
        self.values["Shovel uses"]["text"] = s["digs"]
        self.values["Repairs"]["text"] = s["repairs"]
        self.values["Wrong spots"]["text"] = s["wrong"]
        self.values["Grades"]["text"] = ", ".join("%s %d" % t for t in sorted(s["tiers"].copy().items())) or "-"
        if s["last_reward"] and s["last_reward"] != self.shown_reward:
            img = cv2.imread(s["last_reward"])
            if img is not None:
                self.reward_img = to_photo(cv2.resize(img, (288, 162), interpolation=cv2.INTER_AREA))
                self.reward.config(image=self.reward_img)
                self.shown_reward = s["last_reward"]

        p = m.p
        heat = cv2.applyColorMap((255 * p / p.max()).astype(np.uint8), cv2.COLORMAP_INFERNO)
        self.map_img = to_photo(cv2.resize(heat, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_NEAREST))
        c = self.canvas
        c.delete("all")
        c.create_image(0, 0, image=self.map_img, anchor="nw")
        at = lambda x, y: ((x - self.org[0]) * SCALE, (y - self.org[1]) * SCALE)
        c.create_rectangle(*at(*am.ZONE[:2]), *at(*am.ZONE[2:]), outline="#888")
        if m.pos is not None:
            x, y = at(*m.pos)
            c.create_oval(x - 5, y - 5, x + 5, y + 5, fill=colour, outline="white", width=2)

    def close(self):
        if self.emu:
            self.emu.cancelled = True
        if self.thread:
            self.thread.join(3)            # let it release the joystick
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()

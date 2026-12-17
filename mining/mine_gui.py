"""Window for auto_mine.py: start/stop, live stats, a map of where the treasure may be, and rewards.

Standalone: uses only files in this folder, none of the fishing scripts.
    python mine_gui.py                # one tab per LDPlayer window, press Start in each
    python mine_gui.py --start 0 1    # start mining LDPlayer and LDPlayer-1 right away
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
MAP_W, MAP_H = 294, 334


def to_photo(img):
    return tk.PhotoImage(data=base64.b64encode(cv2.imencode(".png", img)[1].tobytes()))


class Panel:
    """One LDPlayer window: its own tab, miner, stats and log."""

    def __init__(self, book, index, name):
        self.book, self.index, self.name = book, index, name
        self.lines = queue.Queue()
        self.thread = self.emu = self.miner = None
        self.started = self.ended = None
        self.shown_reward = None
        self.tab = ttk.Frame(book)
        book.add(self.tab, text=name)

        top = ttk.Frame(self.tab, padding=8)
        top.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.button = ttk.Button(top, text="Start", command=self.toggle)
        self.button.pack(side="left")
        ttk.Label(top, text="Stop after rewards (0 = never)").pack(side="left", padx=(12, 4))
        self.limit = ttk.Spinbox(top, from_=0, to=999, width=5)
        self.limit.set(0)
        self.limit.pack(side="left")
        self.repair = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="Repair shovel", variable=self.repair).pack(side="left", padx=(12, 0))
        self.follow = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="Walk between the two areas", variable=self.follow).pack(side="left", padx=(12, 0))

        stats = ttk.LabelFrame(self.tab, text="Stats", padding=8)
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

        box = ttk.LabelFrame(self.tab, text="Search map (brighter = more likely)", padding=8)
        box.grid(row=1, column=1, sticky="nsew", padx=(0, 8))
        self.canvas = tk.Canvas(box, width=MAP_W, height=MAP_H, bg="#222")
        self.canvas.pack()

        self.text = scrolledtext.ScrolledText(self.tab, width=92, height=11, state="disabled", font=("Consolas", 9))
        self.text.grid(row=2, column=0, columnspan=2, padx=8, pady=8)

    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def toggle(self):
        if self.running():
            self.stop()
        else:
            self.start()

    def stop(self):
        if self.running() and self.emu:
            self.emu.cancelled = True
            self.values["Status"]["text"] = "Stopping..."

    def start(self):
        if self.running():
            return
        try:
            limit = max(0, int(self.limit.get()))
        except ValueError:
            self.lines.put("'Stop after rewards' must be a number")
            return
        self.emu = self.miner = None
        self.started, self.ended = time.time(), None
        self.values["Status"]["text"] = "Running"
        self.thread = threading.Thread(target=self.work, args=(self.index, limit, not self.repair.get(), not self.follow.get()), daemon=True)
        self.thread.start()

    def work(self, index, limit, no_repair, stay):
        am.log_listeners().append(self.lines.put)
        try:
            self.emu = am.Emulator(index)
            self.miner = am.Miner(self.emu, argparse.Namespace(max_rewards=limit, dry_run=False, max_digs=100,
                                                                   no_repair=no_repair, stay=stay))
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
        running = self.running()
        self.button["text"] = "Stop" if running else "Start"
        if self.started and not running:
            self.values["Status"]["text"] = "Stopped"
        title = self.name                  # state of every window at a glance
        if self.started:
            title += " - %s, %d rewards" % ("running" if running else "STOPPED", self.miner.state["rewards"] if self.miner else 0)
        if self.book.tab(self.tab, "text") != title:
            self.book.tab(self.tab, text=title)
        if self.miner and self.book.select() == str(self.tab):
            self.show(self.miner)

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

        p, zone = m.p, m.zone
        if p.shape != m.gx.shape:          # just found out which area it is
            return
        scale = min(MAP_W / p.shape[1], MAP_H / p.shape[0])
        heat = cv2.applyColorMap((255 * p / p.max()).astype(np.uint8), cv2.COLORMAP_INFERNO)
        self.map_img = to_photo(cv2.resize(heat, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST))
        c = self.canvas
        c.delete("all")
        c.create_image(0, 0, image=self.map_img, anchor="nw")
        at = lambda x, y: ((x - zone[0] + 12) * scale, (y - zone[1] + 12) * scale)
        c.create_rectangle(*at(*zone[:2]), *at(*zone[2:]), outline="#888")
        if m.pos is not None:
            x, y = at(*m.pos)
            c.create_oval(x - 5, y - 5, x + 5, y + 5, fill=colour, outline="white", width=2)


class App:
    def __init__(self, root, start=()):
        self.root, self.panels = root, {}
        root.title("Auto Mining")
        root.resizable(False, False)
        top = ttk.Frame(root, padding=(8, 8, 8, 0))
        top.pack(fill="x")
        ttk.Button(top, text="Find windows", command=self.refresh).pack(side="left")
        ttk.Button(top, text="Stop all", command=self.stop_all).pack(side="left", padx=8)
        self.note = ttk.Label(top)
        self.note.pack(side="left")
        self.book = ttk.Notebook(root)
        self.book.pack(padx=8, pady=8)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        for i in start:
            if i in self.panels:
                self.panels[i].start()
        started = [p for i, p in self.panels.items() if i in start]
        if started:
            self.book.select(started[0].tab)
        self.tick()

    def refresh(self):
        """One tab per running LDPlayer window. Tabs of closed windows go, unless they are still mining."""
        try:
            found = dict(am.list_instances())
        except OSError as e:
            self.note["text"] = "Can't list LDPlayer windows: %s" % e
            return
        for i in [i for i, p in self.panels.items() if i not in found and not p.running()]:
            self.panels.pop(i).tab.destroy()
        for i, name in found.items():
            if i not in self.panels:
                self.panels[i] = Panel(self.book, i, name)
        self.note["text"] = "" if self.panels else "No running LDPlayer window found"

    def stop_all(self):
        for p in self.panels.values():
            p.stop()

    def tick(self):
        for p in self.panels.values():
            p.tick()
        self.root.after(300, self.tick)

    def close(self):
        self.stop_all()
        for p in self.panels.values():
            if p.thread:
                p.thread.join(3)           # let it release the joystick
        self.root.destroy()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, nargs="+", default=[], metavar="INDEX", help="start mining these LDPlayer windows")
    args = ap.parse_args()
    root = tk.Tk()
    App(root, args.start)
    root.mainloop()

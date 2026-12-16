"""Auto-mining for Play Together's excavation area ("Khu vuc khai quat co vat") on LDPlayer.

    python mine_gui.py                   # window with stats
    python auto_mine.py                  # LDPlayer-2, runs until Ctrl+C
    python auto_mine.py --max-rewards 10 # stop after 10 rewards
    python auto_mine.py --dry-run        # find red but don't dig (stops at the first red)

Start with the shovel equipped, standing in the excavation area, no menus open.

How it works: the pulsing ring in front of the shovel is none / yellow (weak) / blue (stronger) /
red (dig here). Each reading limits how far away the treasure is, so the script keeps a probability
map of the area, walks to the most promising spot, and on red keeps digging until the reward card
appears, then opens it. Reward screenshots go to output/rewards. Positions come from the in-game
map, which is opened briefly now and then.

The signal is read from the game's memory (ring_memory.py), which crowds, pets and night can't hide.
The screen is only used for the map, the reward card, speech bubbles and the repair dialog.

Screen capture uses LDPlayer's own library (ADB screenshots leak ~2.5 MB each inside LDPlayer, so don't
go back to them); input uses window messages, so your mouse and keyboard stay free.
"""
import argparse, ctypes, glob, math, os, subprocess, sys, time
from ctypes import wintypes as wt
import cv2
import numpy as np

from ring_memory import RingMemory

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS, OUT = os.path.join(HERE, "assets"), os.path.join(HERE, "output")
os.makedirs(os.path.join(OUT, "rewards"), exist_ok=True)
LD = r"C:\LDPlayer\LDPlayer9"
# ---- screen layout (960x540 game resolution) ----
STICK, STICK_R = (151, 403), 60
DIG_BTN, MAP_BTN, MAP_CLOSE = (762, 331), (915, 140), (923, 36)
REPAIR_BTN = (480, 390)
OPEN_BTN, CONTINUE = (771, 454), (480, 505)   # reward card "MO", then "tap to continue"
MAP_ME = (480, 268)            # the map is always centred on the player
# ---- world, in map pixels relative to the dig icon (y down) ----
ZONE = (-62, -64, 60, 78)      # x0, y0, x1, y1 we are willing to walk in
# the cliff on the east side is one-way: this is the road back in, from just outside it
WAY_BACK = [(98, 0), (94, -72), (120, -96), (116, -135), (205, -140), (205, -182), (140, -197), (78, -188), (74, -72), (30, -30)]
# how close the treasure is at each colour, measured by criss-crossing two treasures
R_RED, R_BLUE, R_YEL = 4.8, 11.0, 26.5
AHEAD = -1.0                   # the reading lags slightly behind where we are

NO_WINDOW = 0x08000000                     # no console flash when started from the GUI
u32 = ctypes.windll.user32
u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]


class Stop(Exception):
    pass


log_listeners = []                         # the GUI adds itself here


def log(*a):
    line = " ".join([time.strftime("%H:%M:%S")] + [str(x) for x in a])
    if sys.stdout:
        print(line.encode("ascii", "replace").decode(), flush=True)
    for fn in log_listeners:
        fn(line)


def list_instances():
    """Running LDPlayer instances as (index, name)."""
    out = subprocess.run([LD + r"\ldconsole.exe", "list2"], stdout=subprocess.PIPE, creationflags=NO_WINDOW).stdout
    rows = [l.split(",") for l in out.decode("utf8", "ignore").splitlines()]
    return [(int(x[0]), x[1]) for x in rows if len(x) > 4 and x[4] == "1"]


def reward_tier(f):
    """Reward grade from the background colour of the reward screen."""
    b, g, r = (int(v) for v in np.median(f[470:530, 20:200].reshape(-1, 3), 0))
    if g > r + 40 and g > b + 40:
        return "TRENDY"
    if r > g + 80 and b > g + 80:
        return "PINK"                      # rarer; has a longer reveal
    if b > r + 60:
        return "LUXURY"
    if abs(r - g) < 25 and r > b + 15:
        return "BASIC"
    return "OTHER"


class Emulator:
    def __init__(self, index):
        out = subprocess.run([LD + r"\ldconsole.exe", "list2"], stdout=subprocess.PIPE, creationflags=NO_WINDOW).stdout
        row = [l.split(",") for l in out.decode("utf8", "ignore").splitlines() if l.startswith("%d," % index)]
        if not row or row[0][3] == "0":
            raise Stop("LDPlayer index %d is not running" % index)
        self.hwnd = int(row[0][3])
        self.size = int(row[0][7]), int(row[0][8])
        self.last_shot = 0
        self.vm_pid = int(row[0][6])
        lib = ctypes.WinDLL(LD + r"\ldopengl64.dll")
        lib.CreateScreenShotInstance.restype = ctypes.c_void_p
        lib.CreateScreenShotInstance.argtypes = [ctypes.c_uint, ctypes.c_uint]
        self.cam = lib.CreateScreenShotInstance(index, int(row[0][5]))
        if not self.cam:
            raise Stop("LDPlayer's screen capture didn't start")
        table = ctypes.cast(ctypes.cast(self.cam, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        self.capture = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(table[1])
        self.held = None
        self.cancelled = False             # set from another thread to stop cleanly
        if self.shot().shape[:2] != (540, 960):
            raise Stop("Expected a 960x540 game resolution")

    def check(self):
        if self.cancelled:
            raise Stop("stopped by user")

    def shot(self, pace=.2):
        if self.cancelled:
            raise Stop("stopped by user")
        time.sleep(max(0, self.last_shot + pace - time.time()))
        self.last_shot = time.time()
        for _ in range(5):
            buf = self.capture(self.cam)
            if buf:
                w, h = self.size
                a = np.ctypeslib.as_array(ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8)), (h, w, 3))
                return a[::-1].copy()      # rows come bottom-up, already BGR
            time.sleep(.3)
        raise Stop("No picture from LDPlayer (was it closed?)")

    def _post(self, msg, wp, x, y):
        r = wt.RECT()
        u32.GetClientRect(self.hwnd, ctypes.byref(r))
        u32.PostMessageW(self.hwnd, msg, wp, (int(y * r.bottom / 540) << 16) | int(x * r.right / 960))

    def tap(self, p):
        self._post(0x201, 1, *p)
        time.sleep(.06)
        self._post(0x202, 0, *p)

    def stick(self, d):
        x, y = STICK
        self._post(0x201, 1, x, y)
        time.sleep(.03)
        for k in (.5, 1):
            self.held = (x + STICK_R * k * d[0], y + STICK_R * k * d[1])
            self._post(0x200, 1, *self.held)
            time.sleep(.02)

    def release(self):
        if self.held:
            self._post(0x202, 0, *self.held)
            self.held = None


def scene_moved(a, b):
    """Standing still changes ~1% of the pixels (pets, snow), walking at least 5%."""
    return (np.abs(a - b).max(2) > 6).mean() > .04


class Miner:
    def __init__(self, emu, args):
        self.e, self.a = emu, args
        self.rng = np.random.default_rng()
        self.patch = cv2.imread(os.path.join(ASSETS, "map_patch.png"))   # static piece of the map east of the area
        self.face = (0., 1.)               # screen direction we face
        self.speed = 24.                   # map px per second, calibrated
        gx, gy = np.meshgrid(np.arange(ZONE[0] - 12, ZONE[2] + 13, 1.), np.arange(ZONE[1] - 12, ZONE[3] + 13, 1.))
        self.gx, self.gy = gx, gy
        self.pos = self.yaw = None
        self.state = {"signal": "-", "rewards": 0, "digs": 0, "wrong": 0, "repairs": 0, "tiers": {}, "last_reward": None}
        self.bubbles = [cv2.imread(p) for p in glob.glob(os.path.join(ASSETS, "bubbles", "*.png"))]
        self.broken = cv2.imread(os.path.join(ASSETS, "shovel-broken.png"))
        self.repair_title = cv2.imread(os.path.join(ASSETS, "repair-title.png"))
        self.repair_price = cv2.imread(os.path.join(ASSETS, "repair-price.png"))
        self.hud = cv2.imread(os.path.join(ASSETS, "hud_icon.png"))
        self.mem = None
        self.avoid = []                    # (x, y, until): signals we could not pin down
        self.reset()

    def connect_memory(self):
        log("looking for the signal in memory (about 20 s)...")
        self.mem = self.mem or RingMemory(self.e.vm_pid)
        for attempt in range(3):
            if self.mem.find(self.e.check):
                log("found the signal in memory")
                return
            log("  not found (%d matches), trying again" % self.mem.matches)
        raise Stop("Can't find the signal in memory. Hold the shovel in the excavation area and start again; "
                   "if it keeps failing, a game update probably changed it")

    def level(self):
        """Signal from memory as '.', 'Y', 'B' or 'R'."""
        v = self.mem.signal()
        if v is None:
            self.e.release()
            log("lost the signal in memory")
            self.connect_memory()
            v = self.mem.signal() or 0
        return ".YBR"[v]

    # ---- position -------------------------------------------------------
    def locate(self):
        """Open the map, read our position relative to the dig icon, close it."""
        for _ in range(3):
            self.e.tap(MAP_BTN)
            best = None
            end = time.time() + 4
            while time.time() < end:
                f = self.e.shot()
                p = self.match_map(f)
                if p:
                    if p == best:          # stopped moving
                        break
                    best = p
            self.e.tap(MAP_CLOSE)
            time.sleep(.7)
            if best:
                self.pos = np.array([MAP_ME[0] - best[0], MAP_ME[1] - best[1]], float)
                self.since_fix = 0
                return self.pos
        cv2.imwrite(os.path.join(OUT, "stopped.png"), self.e.shot())
        raise Stop("Can't recognise the map (too far away, or a menu is open). See stopped.png")

    def match_map(self, f):
        """Screen position of the dig icon on the open map, or None if the map isn't showing."""
        # one half can be off-screen when we are far north or south
        for tpl, down in ((self.patch, 0), (self.patch[:125], 0), (self.patch[125:], 125)):
            _, _, _, loc = cv2.minMaxLoc(cv2.matchTemplate(f, tpl, cv2.TM_CCOEFF_NORMED))
            got = f[loc[1]:loc[1] + tpl.shape[0], loc[0]:loc[0] + tpl.shape[1]].astype(int)
            if (np.abs(got - tpl).max(2) < 14).mean() > .6:     # other players' dots hide some of it
                return loc[0] - 100, loc[1] - down + 137
        return None

    def outside(self):
        x, y = self.pos
        return x > ZONE[2] + 8 or y < ZONE[1] - 20 or y > ZONE[3] + 20 or x < ZONE[0] - 20

    def go_back(self):
        """We ended up outside the area: follow the road back in, checking the map at every corner."""
        log("outside the excavation area at (%.0f,%.0f), walking back in" % tuple(self.pos))
        start = int(np.argmin([np.hypot(*(self.pos - w)) for w in WAY_BACK[:-1]]))
        if self.pos[0] > ZONE[2] + 8 or self.pos[1] < -80:
            way = WAY_BACK[start:]
        else:                              # west and south have no cliff: go straight in
            way = [(min(max(self.pos[0], -25), 40), min(max(self.pos[1], -35), 45))]
        for w in way:
            for _ in range(10):
                v = np.array(w, float) - self.pos
                dist = np.hypot(*v)
                if dist < 9:
                    break
                self.e.stick(self.to_screen(v / dist))
                time.sleep(min(dist / self.speed, 5))
                self.e.release()
                time.sleep(.3)
                self.locate()
                if np.hypot(*(np.array(w) - self.pos)) > dist:
                    self.calibrate()       # going the wrong way: the camera must have been turned
                log("  at (%.0f,%.0f), heading for (%d,%d)" % (self.pos[0], self.pos[1], w[0], w[1]))
            else:
                raise Stop("Couldn't walk back into the area, please move the character there")
        self.reset()

    def calibrate(self):
        """Work out which way the camera points by walking a little and comparing map positions."""
        dirs = [(0, -1), (0, 1), (1, 0), (-1, 0)]
        if self.yaw is not None:           # try walking towards the middle first, not off an edge
            v = self.to_screen(np.array([(ZONE[0] + ZONE[2]) / 2., (ZONE[1] + ZONE[3]) / 2.]) - self.pos)
            dirs.sort(key=lambda d: -(d[0] * v[0] + d[1] * v[1]))
        for d in dirs * 2:
            a = self.locate().copy()
            self.e.stick(d); time.sleep(1.); self.e.release(); time.sleep(.3)
            b = self.locate()
            m = b - a
            if 20 < np.hypot(*m) < 28:     # otherwise we slid along a wall: try another direction
                self.yaw = math.atan2(m[1], m[0]) - math.atan2(d[1], d[0])
                self.speed = np.hypot(*m)
                self.face = d
                log("camera yaw %.0f deg, speed %.1f, position %s" % (math.degrees(self.yaw), self.speed, b))
                return
        raise Stop("Can't walk freely here: move the character to open snow and start again")

    def to_screen(self, v):
        c, s = math.cos(-self.yaw), math.sin(-self.yaw)
        return (v[0] * c - v[1] * s, v[0] * s + v[1] * c)

    def probe(self):
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        return self.pos + AHEAD * np.array([self.face[0] * c - self.face[1] * s, self.face[0] * s + self.face[1] * c])

    # ---- sensing and belief ---------------------------------------------
    def reset(self):
        self.p = np.ones_like(self.gx) / self.gx.size
        self.seen = self.close = False

    def read(self):
        time.sleep(.15)                    # let it catch up after stopping
        return self.level()

    def avoided(self, q):
        self.avoid = [a for a in self.avoid if a[2] > time.time()]
        return any(np.hypot(q[0] - x, q[1] - y) < R_YEL for x, y, _ in self.avoid)

    def observe(self, c, q=None):
        q = self.probe() if q is None else q
        if c == "Y" and self.avoided(q):
            return                         # the one we gave up on
        d = np.hypot(self.gx - q[0], self.gy - q[1])
        lo, hi = {"R": (-9, R_RED), "B": (R_RED, R_BLUE), "Y": (R_BLUE, R_YEL), ".": (R_YEL, 999)}[c]
        w = 1.2
        like = 1 / (1 + np.exp(-(d - lo) / w)) / (1 + np.exp((d - hi) / w)) + .02
        ev = (self.p * like).sum()
        if self.seen and ev < .1 * like.mean():
            log("  readings contradict each other, searching around here again")
            self.reset()
            self.p = np.exp(-d ** 2 / (2 * 15. ** 2)) + .05
            self.p /= self.p.sum()
        self.p *= like
        self.p = .98 * self.p / self.p.sum() + .02 / self.p.size
        self.seen |= c in "RBY"
        self.close |= c in "RB"

    def next_goal(self):
        r = R_RED if self.close else R_BLUE if self.seen else R_YEL * .8
        k = int(2 * r) | 1
        ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)).astype(float)
        mass = cv2.filter2D(self.p, -1, ker, borderType=cv2.BORDER_CONSTANT)
        q = self.probe()
        dist = np.hypot(self.gx - q[0], self.gy - q[1])
        score = mass / (dist + (8 if self.seen else 25))
        inside = (self.gx >= ZONE[0]) & (self.gx <= ZONE[2]) & (self.gy >= ZONE[1]) & (self.gy <= ZONE[3])
        score[~inside | (dist < 1)] = 0
        for x, y, _ in self.avoid:
            score[np.hypot(self.gx - x, self.gy - y) < R_YEL] *= .01
        i = np.unravel_index(score.argmax(), score.shape)
        return np.array([self.gx[i], self.gy[i]])

    # ---- actions --------------------------------------------------------
    def walk_to(self, goal):
        """Walk towards goal while reading the signal. Stops as soon as it gets stronger or we lose it.

        Returns True if something was in the way.
        """
        v = goal - self.pos
        dist = max(np.hypot(*v) - AHEAD, 1.)
        v = v / max(np.hypot(*v), .01)
        if not v.any():
            v = np.array([0., 1.])
        self.face = self.to_screen(v)
        dur = dist / self.speed
        start = self.pos.copy()
        now = self.level()
        prev, still, checked, sampled = None, 0, 0, -9.
        self.e.stick(self.face)
        t = time.time()
        while time.time() - t < dur:
            self.e.check()
            c = self.level()
            gone = self.speed * (time.time() - t)
            if c != now or gone - sampled > 3:
                self.observe(c, start + v * (gone + AHEAD))
                sampled = gone
            if c == "Y" and self.avoided(start + v * gone):
                c = "."
            if c == "R" or (c != now and (".YBR".index(c) > ".YBR".index(now) or now in "BR")):
                break
            now = c
            if time.time() - checked > .2:
                checked = time.time()
                g = self.e.shot(0)[60:445, 100:640].astype(int)
                still = still + 1 if prev is not None and not scene_moved(prev, g) else 0
                prev = g
                if still >= 3:
                    break
            time.sleep(.01)
        self.e.release()
        self.pos = start + v * self.speed * (time.time() - t + .02)
        self.since_fix += 1
        return still >= 3

    def hud_visible(self, f):
        return cv2.minMaxLoc(cv2.matchTemplate(f[110:160, 888:940], self.hud, cv2.TM_CCOEFF_NORMED))[1] > .8

    @staticmethod
    def card_visible(f):
        white = all(f[y, x].min() > 245 for x, y in ((620, 300), (920, 300), (770, 420)))
        blue = all(f[454, x][0] > 200 and f[454, x][2] < 120 for x in (720, 820))
        return white and blue

    def bubble_visible(self, f):
        """A speech bubble in place of our name tag: the game saying we dug in the wrong place.

        Matches the pictures in the bubbles folder, or any white bubble there. New ones are saved to
        that folder. Frames are always 960x540, whatever the window size.
        """
        area = f[160:245, 340:620]
        if cv2.minMaxLoc(cv2.matchTemplate(area, self.broken, cv2.TM_CCOEFF_NORMED))[1] > .75:
            return False                   # "the item is broken": says nothing about the spot
        for b in self.bubbles:
            if cv2.minMaxLoc(cv2.matchTemplate(area, b, cv2.TM_CCOEFF_NORMED))[1] > .75:
                return True
        if (f[188:224, 420:540].min(2) > 245).mean() > .5:
            b = f[186:226, 398:562].copy()
            self.bubbles.append(b)
            cv2.imwrite(os.path.join(ASSETS, "bubbles", time.strftime("new-%Y%m%d-%H%M%S.png")), b)
            return True
        return False

    def repair_if_asked(self, f):
        """Answer the "repair the broken item?" dialog. True if it was there.

        Only pays when the button shows the usual 4000 in-game cash, never gems or another price.
        """
        like = lambda area, t: cv2.minMaxLoc(cv2.matchTemplate(area, t, cv2.TM_CCOEFF_NORMED))[1]
        if like(f[80:130, 340:620], self.repair_title) < .85:
            return False
        if getattr(self.a, "no_repair", False):
            raise Stop("The shovel is broken and repairing is switched off")
        if like(f[358:422, 400:560], self.repair_price) < .93:
            cv2.imwrite(os.path.join(OUT, "stopped.png"), f)
            raise Stop("The repair price isn't the usual 4000 cash, please repair it yourself. See stopped.png")
        self.e.tap(REPAIR_BTN)
        self.state["repairs"] += 1
        log("shovel repaired for 4000 cash")
        time.sleep(2)
        if like(self.e.shot()[80:130, 340:620], self.repair_title) > .85:
            raise Stop("The repair didn't go through")
        return True

    def dig(self):
        """Dig for as long as the signal stays red; rare items can take many digs.

        The signal holds steady between digs and drops the moment the treasure is out, just before the
        reward card. Returns the number of digs, 0 if it was still red after max_digs, -1 if a speech
        bubble says this is the wrong spot, or None if the signal went away without a reward.
        """
        end = time.time() + 7              # let a bubble from an earlier dig fade first
        while self.bubble_visible(self.e.shot()) and time.time() < end:
            time.sleep(.3)
        n, gone = 0, None                  # gone: since when the signal isn't red any more
        while n < self.a.max_digs or gone:
            if not gone:
                self.e.tap(DIG_BTN)
                n += 1
                self.state["digs"] += 1
                if n % 10 == 0:
                    log("  %d digs and still red, carrying on" % n)
            end = time.time() + self.rng.integers(low=1300, high=1900, size=1)[0] / 1000.0
            while time.time() < end:
                f = self.e.shot()
                if self.card_visible(f):
                    self.collect()
                    return n
                if self.repair_if_asked(f):
                    n -= 1                 # that tap opened the dialog, it wasn't a dig
                    self.state["digs"] -= 1
                    break
                if self.bubble_visible(f):
                    return -1
                if self.level() == "R":
                    gone = None
                elif not gone:
                    gone = time.time()
                elif time.time() - gone > 6:
                    return None
        return 0

    def collect(self):
        end, saved = time.time() + 25, False
        while time.time() < end:
            f = self.e.shot()
            if self.card_visible(f):
                self.e.tap(OPEN_BTN)
                time.sleep(1.2)
            elif self.hud_visible(f):
                time.sleep(.5)
                if self.hud_visible(self.e.shot()):
                    return
            else:
                if not saved:              # reward screen: keep a picture of it
                    time.sleep(.6)
                    os.makedirs(os.path.join(OUT, "rewards"), exist_ok=True)
                    f = self.e.shot()
                    if reward_tier(f) == "PINK":
                        time.sleep(2.5)    # wait for the reveal
                        f = self.e.shot()
                    path = os.path.join(OUT, "rewards", time.strftime("%Y%m%d-%H%M%S.png"))
                    cv2.imwrite(path, f)
                    tier = reward_tier(f)
                    self.state["tiers"][tier] = self.state["tiers"].get(tier, 0) + 1
                    self.state["last_reward"] = path
                    saved = True
                self.e.tap(CONTINUE)
                time.sleep(.9)
        cv2.imwrite(os.path.join(OUT, "stopped.png"), self.e.shot())
        raise Stop("Unexpected screen after the reward. See stopped.png")

    def run(self):
        self.connect_memory()
        self.calibrate()
        if self.outside():
            self.go_back()
        wrong = 0                          # "no signal" bubbles in a row
        digs = fails = moves = blocked = chase = 0
        t0 = time.time()
        while not self.a.max_rewards or digs < self.a.max_rewards:
            c = self.read()
            q = self.probe()
            self.state["signal"] = c
            log("at (%.1f,%.1f) signal %s" % (q[0], q[1], {"R": "RED", "B": "blue", "Y": "yellow", ".": "none"}[c]))
            if c == "R" and not (ZONE[0] - 10 < q[0] < ZONE[2] + 10 and ZONE[1] - 10 < q[1] < ZONE[3] + 10):
                log("  outside the area, not digging")
                c, self.since_fix = "X", 99
            if c == "R":
                if self.a.dry_run:
                    log("Red spot found (dry run, not digging).")
                    return
                n = self.dig()
                if n == -1:
                    log("  'no signal' bubble: wrong spot, searching on")
                    self.p[np.hypot(self.gx - q[0], self.gy - q[1]) < R_RED] *= .02
                    self.p /= self.p.sum()
                    wrong += 1
                    self.state["wrong"] += 1
                    if wrong >= 4:
                        cv2.imwrite(os.path.join(OUT, "stopped.png"), self.e.shot())
                        raise Stop("4 wrong spots in a row, stopping to save the shovel. See stopped.png")
                    if wrong == 2:         # memory says red but the game disagrees: look it up again
                        self.connect_memory()
                    if wrong >= 2:
                        self.locate()
                        if self.outside():
                            self.go_back()
                            continue
                    self.walk_to(self.next_goal())
                    moves += 1
                    continue
                wrong = 0
                moves = chase = 0
                self.reset()
                if n:
                    digs += 1; fails = 0
                    self.state["rewards"] = digs
                    log("*** reward #%d after %d dig(s) (%.1f min, %.0f s each)" % (digs, n, (time.time() - t0) / 60, (time.time() - t0) / digs))
                elif n is None:
                    log("  the signal went away without a reward (somebody else got it?), moving on")
                else:
                    fails += 1
                    log("  no reward after %d digs, moving on" % self.a.max_digs)
                    if fails >= 3:
                        raise Stop("No reward at 3 spots in a row: shovel used up or backpack full?")
                c = "."                    # the spot is spent: look elsewhere
                self.since_fix = 99
            elif c in "BY.":
                self.observe(c)
                chase += c in "BY" and not self.avoided(q)
                if chase >= 35:
                    log("  can't pin this one down (probably just outside the area), searching elsewhere")
                    self.avoid.append((q[0], q[1], time.time() + 180))
                    chase = 0
                    self.reset()
            if c == "X" or blocked or self.since_fix >= 8:
                guess, trusted = self.pos, c != "X" and not blocked
                self.locate()
                if trusted and np.hypot(*(self.pos - guess)) > 12:
                    log("  not where expected, was the camera turned? Recalibrating")
                    self.calibrate()
                    self.reset()
                if self.outside():
                    self.go_back()
                    continue
            goal = self.next_goal()
            blocked = self.walk_to(goal)
            if blocked:                    # don't aim there again for now
                log("  blocked on the way to (%.0f,%.0f)" % tuple(goal))
                self.p[np.hypot(self.gx - goal[0], self.gy - goal[1]) < 6] *= .05
                self.p /= self.p.sum()
            moves += 1
            if moves > 150:
                log("nothing found in 150 moves, resting 30 s before searching again")
                moves = 0
                self.reset()
                for _ in range(30):
                    time.sleep(1)
                    self.e.shot()          # raises if the user pressed Stop


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", type=int, default=2, help="LDPlayer index (LDPlayer-2 = 2)")
    ap.add_argument("--max-rewards", type=int, default=0, help="stop after this many rewards (0 = no limit)")
    ap.add_argument("--max-digs", type=int, default=100, help="give up on a spot that is still red after this many digs")
    ap.add_argument("--no-repair", action="store_true", help="stop when the shovel breaks instead of paying 4000 cash")
    ap.add_argument("--dry-run", action="store_true", help="stop at the first red spot without digging")
    args = ap.parse_args()
    emu = None
    try:
        emu = Emulator(args.index)
        Miner(emu, args).run()
    except Stop as e:
        log("STOPPED:", e)
        sys.exit(1)
    except KeyboardInterrupt:
        log("stopped by user")
    finally:
        if emu:
            emu.release()

"""Auto-mining for Play Together's excavation area ("Khu vuc khai quat co vat") on LDPlayer.

    python mine_gui.py                   # window with stats
    python auto_mine.py                  # LDPlayer-2, runs until Ctrl+C
    python auto_mine.py --max-rewards 10 # stop after 10 rewards
    python auto_mine.py --dry-run        # find red but don't dig (stops at the first red)

Start with the shovel equipped, standing in the excavation area, no menus open.

How it works: the pulsing ring in front of the shovel is none / yellow (weak) / blue (stronger) /
red (dig here). Each reading limits how far away the treasure is, so the script keeps a probability
map of the area, walks to the most promising spot, and on red keeps digging until the reward card
appears, then opens it. Reward screenshots go to output/rewards, and a log of each run with small
pictures of anything unusual to output/logs (run_log.py). The in-game
map is opened once at the start to see where we are.

The signal and the character's position are read from the game's memory (ring_memory.py, pos_memory.py),
which crowds, pets and night can't hide.
The screen is only used for the map, the reward card, speech bubbles and the repair dialog.

Screen capture uses LDPlayer's own library (ADB screenshots leak ~2.5 MB each inside LDPlayer, so don't
go back to them); input uses window messages, so your mouse and keyboard stay free.
"""
import argparse, ctypes, glob, math, os, subprocess, sys, threading, time
from ctypes import wintypes as wt
import cv2
import numpy as np

from nav import Walker, shared, wrap
from pos_memory import PosMemory
from ring_memory import RingMemory
from run_log import RunLog

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS, OUT = os.path.join(HERE, "assets"), os.path.join(HERE, "output")
os.makedirs(os.path.join(OUT, "rewards"), exist_ok=True)
LD = r"C:\LDPlayer\LDPlayer9"
# ---- screen layout (960x540 game resolution) ----
STICK, STICK_R = (151, 403), 60
DIG_BTN, MAP_BTN, MAP_CLOSE = (762, 331), (915, 140), (923, 36)
REPAIR_BTN = (480, 390)
OPEN_BTN, CONTINUE = (771, 454), (480, 505)   # reward card "MO", then "tap to continue"
UNIT = 6.                      # map px per unit of the game's own coordinates
FIX_EVERY = 130                # check the map after walking this far: a walk sometimes goes short
MAP_ME = (480, 268)            # the map is always centred on the player
# ---- world, in map pixels relative to the dig icon (y down) ----
# the cliff on the east side is one-way: this is the road back in, from just outside it
WAY_BACK = [(98, 0), (94, -72), (120, -96), (116, -135), (205, -140), (205, -182), (140, -197), (78, -188), (74, -72), (30, -30)]
# from the shore in the west, where the game sometimes drops us, through the gap in the rocks
WAY_BACK_WEST = [(-98, 48), (-40, 45), (-20, 40)]
# There are two excavation areas on the map; which one we are in is seen from the landmark on the map.
#   zone      x0, y0, x1, y1 we are willing to walk in
#   landmark  picture of a static piece of the map, and where its top left corner is from the dig icon
#   icon      where the dig icon is in the game's own coordinates
#   burst     minute of the hour when the treasures come, for BURST minutes; hardly any outside that
#   cliff     True if stepping off the east side means a long way back
BURST = 17
# the carousel between them can be seen on the map from nearly everywhere; where it is from area 1's dig icon
CAROUSEL = ("map_patch_3.png", 309, -50)
# the way from area 1 to area 2, in map px from area 1's dig icon: both are only open on one side
ROUTE = [(20, -10), (74, -72), (82, -188), (205, -186), (560, -190), (606, -226), (686, -219), (737, -150), (738, -60)]
AREAS = {
    1: dict(zone=(-66, -64, 63, 80), landmark=("map_patch.png", 100, -137), icon=(-61.7, -.9), burst=53, cliff=True),       # west, treasures :53 to :09
    2: dict(zone=(-75, -45, 130, 180), landmark=("map_patch_2.png", 118, -120), icon=(61.3, 14.44), burst=27, cliff=False),  # east, treasures :27 to :43
}
# how close the treasure is at each colour, and how far in front of us that is measured from; fitted to
# 1700 readings around 90 treasures, logged with the position from memory
R_RED, R_BLUE, R_YEL = 3.5, 9.25, 25.5
AHEAD = 1.5

NO_WINDOW = 0x08000000                     # no console flash when started from the GUI
u32 = ctypes.windll.user32
u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]


class Stop(Exception):
    pass


_local = threading.local()


def log_listeners():
    """Who gets this thread's log lines. Each window is mined on its own thread, so logs don't mix."""
    if not hasattr(_local, "listeners"):
        _local.listeners = []
    return _local.listeners


def log(*a):
    line = " ".join([time.strftime("%H:%M:%S")] + [str(x) for x in a])
    if sys.stdout:
        print(line.encode("ascii", "replace").decode(), flush=True)
    for fn in log_listeners():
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
        self.index = index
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
        self.on_frame = None               # gets every screenshot (the run log)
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
                f = a[::-1].copy()         # rows come bottom-up, already BGR
                if self.on_frame:
                    self.on_frame(f)
                return f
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
        self.check()                       # so Stop works during any kind of walking
        x, y = STICK
        self._post(0x201, 1, x, y)
        time.sleep(.03)
        for k in (.5, 1):
            self.held = (x + STICK_R * k * d[0], y + STICK_R * k * d[1])
            self._post(0x200, 1, *self.held)
            time.sleep(.02)

    def steer(self, d):
        """Change direction without letting go of the stick."""
        self.held = (STICK[0] + STICK_R * d[0], STICK[1] + STICK_R * d[1])
        self._post(0x200, 1, *self.held)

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
        self.landmarks = {k: cv2.imread(os.path.join(ASSETS, a["landmark"][0])) for k, a in AREAS.items()}
        self.carousel = cv2.imread(os.path.join(ASSETS, CAROUSEL[0]))
        self.area = None                   # seen on the first look at the map
        self.face = (0., 1.)               # screen direction we face
        self.speed = 24.                   # map px per second, calibrated
        self.set_zone(AREAS[1]["zone"])
        self.speeds = []                   # every walking speed measured; their median is steadier than one
        self.walked = 0.                   # map px since the last look at the map
        self.pos = self.yaw = None
        self.state = {"signal": "-", "rewards": 0, "digs": 0, "wrong": 0, "repairs": 0, "tiers": {}, "last_reward": None}
        self.bubbles = [cv2.imread(p) for p in glob.glob(os.path.join(ASSETS, "bubbles", "*.png"))]
        self.broken = cv2.imread(os.path.join(ASSETS, "shovel-broken.png"))
        self.repair_title = cv2.imread(os.path.join(ASSETS, "repair-title.png"))
        self.pickup = cv2.imread(os.path.join(ASSETS, "pickup-icon.png"))
        self.hud = cv2.imread(os.path.join(ASSETS, "hud_icon.png"))
        self.mem = None
        self.where = None                  # our position in memory, once found
        self.next_camera = 0               # when to look for it again
        self.knows_yaw = False             # the camera direction is read from memory
        self.walker = Walker(self, shared(os.path.join(ASSETS, "walkmap.json"), os.path.join(OUT, "walkmap.json")), log)
        self.log = RunLog(os.path.join(OUT, "logs"), emu.index)
        self.blues = 0
        self.off_before = None             # how far the last walk was off the camera direction, if a lot
        self.small, self.glimpses, self.glimpse, self.ran_in = [], 0, None, 0      # see fiddling()
        self.turned = None                 # how far off the last walk was, if a lot
        self.avoid = []                    # (x, y, until): signals we could not pin down
        self.reset()

    def in_burst(self):
        return (time.localtime().tm_min - AREAS[self.area]["burst"]) % 60 < BURST

    def set_zone(self, zone):
        self.zone = zone
        self.gx, self.gy = np.meshgrid(np.arange(zone[0] - 12, zone[2] + 13, 1.), np.arange(zone[1] - 12, zone[3] + 13, 1.))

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
    def here(self):
        """Our position from memory, relative to the dig icon in map px, or None."""
        p = self.where.read() if self.where else None
        if p is None:
            return None
        x, z = AREAS[self.area]["icon"]
        return np.array([(p[0] - x) * UNIT, (z - p[1]) * UNIT])

    def village(self):
        """Our position from memory in map px from the dig icon of area 1, wherever we are, or None."""
        p = self.where.read() if self.where else None
        if p is None:
            return None
        x, z = AREAS[1]["icon"]
        return np.array([(p[0] - x) * UNIT, (z - p[1]) * UNIT])

    def locate(self):
        """Update our position, from memory if we can."""
        p = self.here()
        if p is None:
            if self.where:
                self.where = None
                log("lost the position in memory")
                self.locate_on_map()
                self.connect_position()
                return self.pos
            return self.locate_on_map()
        self.pos, self.since_fix, self.walked = p, 0, 0.
        return self.pos

    def connect_position(self):
        """Find our position in memory: look for what the map says, then walk to see which copies follow."""
        log("looking for the position in memory (about 20 s)...")
        for attempt in range(2):
            where = PosMemory(self.mem)
            x, z = AREAS[self.area]["icon"]
            n = where.find(x + self.pos[0] / UNIT, z - self.pos[1] / UNIT, keep_going=self.e.check)
            if n:
                for d in ((0, -1), (0, 1), (1, 0), (-1, 0)):
                    seen = [where.sample()]
                    self.e.stick(d)
                    end = time.time() + .9
                    while time.time() < end:
                        time.sleep(.05)
                        seen.append(where.sample())
                    self.e.release()
                    time.sleep(.3)
                    if where.confirm(seen, d):
                        self.where = where
                        self.pos = self.here()
                        log("found the position in memory (%d copies, %d with the camera)" % (len(where.at), len(where.cams)))
                        return
            log("  not found (%d candidates), looking at the map again" % n)
            self.locate_on_map()
        log("can't find the position in memory, using the map instead (less precise)")

    def locate_on_map(self):
        """Open the map, read our position relative to the dig icon, close it."""
        far = None                         # a surprising position, only believed when seen twice
        for _ in range(4):
            self.e.tap(MAP_BTN)
            best = None
            end = time.time() + 4
            while time.time() < end:
                f = self.e.shot()
                if self.card_visible(f):   # a reward we had stopped waiting for is covering the map button
                    log("  a reward card is open, collecting it first")
                    self.log.event("late-card")
                    self.collect()
                    self.reset()
                    break
                p = self.match_map(f)
                if p:
                    if p == best:          # stopped moving
                        break
                    best = p
            self.e.tap(MAP_CLOSE)
            time.sleep(.7)
            if best:
                new = np.array([MAP_ME[0] - best[0], MAP_ME[1] - best[1]], float)
                if self.pos is not None and np.hypot(*(new - self.pos)) > 100 and (
                        far is None or np.hypot(*(new - far)) > 5):
                    far = new
                    continue
                self.pos = new
                self.since_fix, self.walked = 0, 0.
                return self.pos
        raise Stop("Can't recognise the map (too far away, or a menu is open)")

    def match_map(self, f):
        """Screen position of the dig icon on the open map, or None if the map isn't showing."""
        for k in [self.area] if self.area else AREAS:
            patch = self.landmarks[k]
            _, dx, dy = AREAS[k]["landmark"]
            half = patch.shape[0] // 2
            # one half can be off-screen when we are far north or south
            best = None
            for tpl, down in ((patch, 0), (patch[:half], 0), (patch[half:], half)):
                _, _, _, loc = cv2.minMaxLoc(cv2.matchTemplate(f, tpl, cv2.TM_CCOEFF_NORMED))
                got = f[loc[1]:loc[1] + tpl.shape[0], loc[0]:loc[0] + tpl.shape[1]].astype(int)
                fits = (np.abs(got - tpl).max(2) < 14).mean()   # other players' dots hide some of it
                if fits > .6 and (best is None or fits > best[0] + .05):
                    best = fits, (loc[0] - dx, loc[1] - down - dy)
            if best:
                if not self.area:
                    self.area = k
                    self.set_zone(AREAS[k]["zone"])
                    self.reset()
                    log("in excavation area %d" % k)
                return best[1]
        tpl = self.carousel
        _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(f, tpl, cv2.TM_CCOEFF_NORMED))
        if score < .8:
            return None
        icons = {k: (loc[0] - CAROUSEL[1] + (a["icon"][0] - AREAS[1]["icon"][0]) * UNIT,
                     loc[1] - CAROUSEL[2] + (AREAS[1]["icon"][1] - a["icon"][1]) * UNIT) for k, a in AREAS.items()}
        if not self.area:
            k = min(icons, key=lambda k: np.hypot(icons[k][0] - MAP_ME[0], icons[k][1] - MAP_ME[1]))
            self.area = k
            self.set_zone(AREAS[k]["zone"])
            self.reset()
            log("outside the areas, nearest to %d" % k)
        return int(round(icons[self.area][0])), int(round(icons[self.area][1]))

    def outside(self):
        x, y = self.pos
        x0, y0, x1, y1 = self.zone
        return x > x1 + (8 if AREAS[self.area]["cliff"] else 20) or y < y0 - 20 or y > y1 + 20 or x < x0 - 20

    def go_back(self):
        """We ended up outside the area: follow the road back in, checking the map at every corner."""
        log("outside the excavation area at (%.0f,%.0f), walking back in" % tuple(self.pos))
        self.log.event("outside")
        if self.where:
            for attempt in range(3):
                if self.enter():
                    self.locate()
                    self.reset()
                    log("  back in at (%.0f,%.0f)" % tuple(self.pos))
                    return
            raise Stop("Couldn't walk back into the area, please move the character there")
        start = int(np.argmin([np.hypot(*(self.pos - w)) for w in WAY_BACK[:-1]]))
        x0, y0, x1, y1 = self.zone
        if self.area != 1:                 # no cliffs: go straight in
            way = [(min(max(self.pos[0], x0 + 35), x1 - 35), min(max(self.pos[1], y0 + 35), y1 - 35))]
        elif self.pos[0] > x1 + 8 or self.pos[1] < -80:
            way = WAY_BACK[start:]
        elif self.pos[0] < -85:            # on the shore: the gap in the rocks first
            way = WAY_BACK_WEST
        else:                              # west and south have no cliff: go straight in
            way = [(min(max(self.pos[0], -25), 40), min(max(self.pos[1], -35), 45))]
        turned = None                      # how far off the last free walk was, in radians
        for w in way:
            stuck = 0
            for _ in range(30):
                v = np.array(w, float) - self.pos
                dist = np.hypot(*v)
                if dist < 9:
                    break
                a, secs = math.atan2(v[1], v[0]), min(dist / self.speed, 4)
                if stuck % 2:              # something is in the way: step aside, then try again
                    a += math.radians(self.rng.integers(50, 130)) * (1 if stuck // 2 % 4 < 2 else -1)
                    secs = min(1 + stuck * .2, 2.5)
                before = self.pos
                self.e.stick(self.to_screen((math.cos(a), math.sin(a))))
                time.sleep(secs)
                self.e.release()
                time.sleep(.3)
                m = self.locate() - before
                if np.hypot(*m) < .6 * secs * self.speed:
                    stuck += 1
                    turned = None
                else:
                    stuck += stuck % 2     # the side step worked, now straight on
                    off = wrap(math.atan2(m[1], m[0]) - a)
                    if abs(off) < math.radians(25):
                        turned = None
                    elif turned is not None and abs(wrap(off - turned)) < math.radians(15):
                        self.yaw, turned = self.yaw + off, None      # twice the same: the camera was turned
                        log("  the camera was turned, now yaw %.0f deg" % math.degrees(self.yaw))
                    else:
                        turned = off
                log("  at (%.0f,%.0f), heading for (%d,%d)%s" % (self.pos[0], self.pos[1], w[0], w[1], ", stuck" if stuck % 2 else ""))
            else:
                raise Stop("Couldn't walk back into the area, please move the character there")
        self.reset()

    def enter(self):
        """Walk into our area from wherever we are in the village."""
        x0, y0, x1, y1 = self.zone
        dx, dy = ((AREAS[self.area]["icon"][0] - AREAS[1]["icon"][0]) * UNIT, (AREAS[1]["icon"][1] - AREAS[self.area]["icon"][1]) * UNIT)
        p = self.here()
        way = ROUTE if self.area == 2 else ROUTE[::-1]
        if p is not None and ((p[0] < x1 + 5 if self.area == 1 else p[0] > x0 - 15) and y0 - 60 < p[1] < y1 + 100):
            way = []                       # next to it, on the open side
        elif p is not None:                # join the route where it's nearest
            v = self.village()
            way = way[int(np.argmin([len(self.walker.map.route(v, w) or range(9999)) for w in way])):]
        for w in way:
            if not self.walker.go(w, near=14, limit=90):
                break                      # try straight from here
        p = self.here()
        if p is None:
            return False
        inner = np.array([min(max(p[0], x0 + 30), x1 - 30), min(max(p[1], y0 + 30), y1 - 30)])
        return self.walker.go(inner + (dx, dy), limit=90)

    def switch_area(self):
        """Go to the other area."""
        self.area = 3 - self.area
        log("walking to excavation area %d" % self.area)
        self.set_zone(AREAS[self.area]["zone"])
        self.avoid = []
        self.reset()
        t = time.time()
        for attempt in range(3):
            if self.enter():
                log("in excavation area %d after %.0f s" % (self.area, time.time() - t))
                self.locate()
                self.reset()
                return
            self.log.event("lost-way")
            log("  didn't get there, trying again")
            self.locate()
        raise Stop("Couldn't walk to excavation area %d" % self.area)

    def due_elsewhere(self):
        """True when the next treasures come in the other area (and this one's have run out)."""
        if self.where is None or getattr(self.a, "stay", False):
            return False
        return (2 if 10 <= time.localtime().tm_min < 44 else 1) != self.area

    def calibrate(self):
        """Work out which way the camera points by walking a little and comparing map positions.

        One walk can slide along a wall and point the wrong way, so unless it agrees with what we had,
        a second walk in another direction has to confirm it.
        """
        yaw = self.where.yaw() if self.where else None
        if yaw is not None:
            self.yaw, self.speed = yaw, 24.
            log("camera yaw %.0f deg (from memory), position %.0f,%.0f" % (math.degrees(yaw), *self.locate()))
            return
        seen = []
        a = self.locate().copy()
        for turn in (0, 60, -60, 120, -120, 180, 30, -30, 90, -90):
            v = np.array([(self.zone[0] + self.zone[2]) / 2., (self.zone[1] + self.zone[3]) / 2.]) - a     # the middle first, not off an edge
            base = math.atan2(v[1], v[0]) - (self.yaw or 0) + math.radians(turn)
            d = (math.cos(base), math.sin(base))
            self.e.stick(d); time.sleep(1.); self.e.release(); time.sleep(.3)
            b = self.locate().copy()
            m, a = b - a, b
            if not 20 < np.hypot(*m) < 28:             # something was in the way: try another direction
                continue
            yaw = math.atan2(m[1], m[0]) - base
            near = [y for y in seen + ([self.yaw] if self.yaw is not None else []) if abs(wrap(yaw - y)) < math.radians(12)]
            seen.append(yaw)
            if near:
                self.yaw = near[0] + wrap(yaw - near[0]) / 2
                self.speeds.append(np.hypot(*m))
                self.speed = float(np.median(self.speeds[-9:]))
                self.face = d
                log("camera yaw %.0f deg, speed %.1f, position %s" % (math.degrees(wrap(self.yaw)), self.speed, b))
                return
        raise Stop("Can't walk freely here: move the character to open snow and start again")

    def to_screen(self, v):
        yaw = self.where.yaw() if self.where else None
        if yaw is not None:                # no need to work it out from walking
            if self.yaw is not None and abs(wrap(yaw - self.yaw)) > math.radians(25):
                log("  the camera was turned, now yaw %.0f deg" % math.degrees(yaw))
            self.yaw = yaw
        self.knows_yaw = yaw is not None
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
        if self.where:
            self.locate()
            if self.where and len(self.where.at) < 5:
                self.connect_position()    # running out of copies: find fresh ones
            if self.where and not self.where.cams and self.yaw is not None and time.time() > self.next_camera:
                self.next_camera = time.time() + 120
                n = self.where.find_camera(self.yaw, self.e.check)
                log("  %s the camera in memory" % ("found" if n else "didn't find"))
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
        inside = (self.gx >= self.zone[0]) & (self.gx <= self.zone[2]) & (self.gy >= self.zone[1]) & (self.gy <= self.zone[3])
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
        if self.where:
            return self.walk_live(goal)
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
        self.walked += np.hypot(*(self.pos - start))
        return still >= 3

    def fiddling(self, c, q):
        """True when we keep turning around on one spot without getting to red.

        The signal is measured at the shovel, in front of us. Standing on top of the treasure, or with it
        just past the edge of the area, every small turn swings the shovel away from it again.
        """
        if self.glimpse is not None and c != "R":          # was red for a moment
            self.glimpses += 1
        if c in "R.":
            self.small, self.glimpses, self.blues = [], 0, 0
        else:
            self.blues = self.blues + (c == "B") if self.small else int(c == "B")
            self.small = [p for p in self.small if np.hypot(*(p - q)) < 9] + [q]
        self.glimpse = None
        return self.glimpses >= 2 or (len(self.small) >= 6 and self.blues >= 3)

    def run_in(self):
        """Step back from where the treasure must be, and walk straight in so the shovel goes over it."""
        mass = cv2.GaussianBlur(self.p, (0, 0), 2)
        i = np.unravel_index(mass.argmax(), mass.shape)
        spot = np.array([self.gx[i], self.gy[i]])
        x0, y0, x1, y1 = self.zone
        edge = min(spot[0] - x0, x1 - spot[0], spot[1] - y0, y1 - spot[1]) < 8
        u = self.pos - spot
        if edge or np.hypot(*u) < 3 or self.ran_in % 2:    # from the middle of the area, or another side than before
            u = np.array([(x0 + x1) / 2., (y0 + y1) / 2.]) - spot
        u = u / max(np.hypot(*u), .1)
        self.ran_in += 1
        log("  fiddling on the spot, stepping back and coming in again")
        self.small, self.glimpses, self.blues = [], 0, 0
        back = spot + 14 * u
        self.walk_live(np.array([min(max(back[0], x0), x1), min(max(back[1], y0), y1)]), stop="")
        self.walk_live(spot - 2 * u, stop="R")
        self.glimpse = None

    def walk_live(self, goal, stop="change"):
        """walk_to() with the position from memory: knows when it's there, stuck, or about to leave the area.

        stop: "change" stops when the signal gets stronger or we lose it, "R" only at red, "" not for the signal.
        """
        self.locate()
        start, v = self.pos, goal - self.pos
        dist = np.hypot(*v)
        v = v / dist if dist > .01 else np.array([0., 1.])
        self.face = self.to_screen(v)
        x0, y0, x1, y1 = self.zone
        now, sampled, blocked = self.level(), start, False
        track = [(time.time(), start)]     # the last half second
        self.e.stick(self.face)
        t = shown = time.time()
        while time.time() - t < dist / self.speed + 1.5:
            self.e.check()
            p = self.here()
            if p is None:
                break
            self.pos = p
            c = self.level()
            if c != now or np.hypot(*(p - sampled)) > 3:
                self.observe(c, p + AHEAD * v)
                sampled = p
            if c == "Y" and self.avoided(p):
                c = "."
            if c == "R" and stop:
                self.glimpse = p
                break
            if stop == "change" and c != now and (".YBR".index(c) > ".YBR".index(now) or now in "BR"):
                break
            now = c
            if np.dot(goal - p, v) < 1.5:  # it rolls on a little
                break
            if (p[0] > x1 + 5 and v[0] > 0) or (p[0] < x0 - 8 and v[0] < 0) or (p[1] > y1 + 8 and v[1] > 0) or (
                    p[1] < y0 - 8 and v[1] < 0):
                break                      # leaving the area
            track = [q for q in track if time.time() - q[0] < .5] + [(time.time(), p)]
            if time.time() - t > .6 and not self.knows_yaw:       # full speed in another direction: the camera was turned
                w, dt = p - track[0][1], time.time() - track[0][0]
                off = wrap(math.atan2(w[1], w[0]) - math.atan2(v[1], v[0]))
                if dt > .35 and abs(off) > math.radians(20) and np.hypot(*w) > .9 * self.speed * dt:
                    self.yaw = wrap(self.yaw + off)
                    log("  the camera was turned, now yaw %.0f deg" % math.degrees(self.yaw))
                    v = (goal - p) / max(np.hypot(*(goal - p)), .1)
                    self.face = self.to_screen(v)
                    self.e.steer(self.face)
                    start, t, dist, track = p, time.time(), np.hypot(*(goal - p)), [(time.time(), p)]
            if time.time() - t > .8 and np.hypot(*(p - track[0][1])) < 3:      # would be 12 when walking freely
                blocked = True
                break
            if time.time() - shown > 1:    # for the log, and in case a reward card is late
                shown = time.time()
                if self.card_visible(self.e.shot(0)):
                    self.e.release()
                    log("  a reward card is open, collecting it first")
                    self.log.event("late-card")
                    self.collect()
                    self.reset()
                    return False
            time.sleep(.02)
        self.e.release()
        self.log.line("    walk (%.0f,%.0f) to (%.0f,%.0f), got to (%.0f,%.0f) in %.1f s, stick (%.2f,%.2f), yaw %.0f%s" % (
            start[0], start[1], goal[0], goal[1], self.pos[0], self.pos[1], time.time() - t, self.face[0], self.face[1],
            math.degrees(self.yaw), " from memory" if self.knows_yaw else ""))
        m = self.pos - start
        if self.knows_yaw and np.hypot(*m) > 12 and np.hypot(*m) > .88 * self.speed * (time.time() - t):
            off, before = wrap(math.atan2(m[1], m[0]) - math.atan2(v[1], v[0])), self.off_before
            self.off_before = off if abs(off) > math.radians(20) else None
            # once can be sliding around something; twice the same, in different places, can't
            if before is not None and self.off_before is not None and abs(wrap(off - before)) < math.radians(12):
                self.off_before = None
                log("  walked another way than the camera says, not trusting it for now")
                self.log.event("camera")
                self.where.cams = []       # go by how we walk, and look for the camera again later
                self.knows_yaw, self.next_camera = False, time.time() + 30
        if not blocked and not self.knows_yaw and np.hypot(*m) > 10:          # keep the camera direction right
            off = wrap(math.atan2(m[1], m[0]) - math.atan2(v[1], v[0]))
            if abs(off) < math.radians(15):
                self.yaw, self.turned = self.yaw + off / 2, None
            elif self.turned is not None and abs(wrap(off - self.turned)) < math.radians(15):
                self.yaw, self.turned = self.yaw + off, None
                log("  the camera was turned, now yaw %.0f deg" % math.degrees(wrap(self.yaw)))
            else:                          # could be sliding along something: believe it when it happens twice
                self.turned = off
        return blocked

    def hud_visible(self, f):
        return cv2.minMaxLoc(cv2.matchTemplate(f[110:160, 888:940], self.hud, cv2.TM_CCOEFF_NORMED))[1] > .8

    @staticmethod
    def card_visible(f):
        white = all(f[y, x].min() > 245 for x, y in ((620, 300), (920, 300), (770, 420)))
        blue = all(f[454, x][0] > 200 and f[454, x][2] < 120 for x in (720, 820))
        return white and blue

    def bubble_visible(self, f):
        """A speech bubble in place of our name tag: the game saying we dug in the wrong place.

        Only the pictures in the bubbles folder count. Other bubbles are logged but don't stop the digging:
        "Cai do la gi the~?" (what's that?) for one comes just before a reward. Frames are always 960x540,
        whatever the window size.
        """
        area = f[160:300, 340:620]         # how low it is depends on how tall the character is
        if cv2.minMaxLoc(cv2.matchTemplate(area, self.broken, cv2.TM_CCOEFF_NORMED))[1] > .75:
            return False                   # "the item is broken": says nothing about the spot
        for b in self.bubbles:
            if cv2.minMaxLoc(cv2.matchTemplate(area, b, cv2.TM_CCOEFF_NORMED))[1] > .75:
                return True
        if (f[188:224, 420:540].min(2) > 245).mean() > .5:
            if self.log.event("other-bubble", lead_up=False, gap=10):
                log("  a bubble that isn't about a wrong spot, carrying on")
        return False

    def repair_if_asked(self, f):
        """Answer the "repair the broken item?" dialog. True if it was there.

        The price depends on the shovel, and is always in-game cash.
        """
        like = lambda area, t: cv2.minMaxLoc(cv2.matchTemplate(area, t, cv2.TM_CCOEFF_NORMED))[1]
        if like(f[80:130, 340:620], self.repair_title) < .85:
            return False
        if getattr(self.a, "no_repair", False):
            raise Stop("The shovel is broken and repairing is switched off")
        self.log.event("repair", lead_up=False)    # shows the price
        self.e.tap(REPAIR_BTN)
        self.state["repairs"] += 1
        log("shovel repaired")
        time.sleep(2)
        if like(self.e.shot()[80:130, 340:620], self.repair_title) > .85:
            raise Stop("The repair didn't go through")
        return True

    def pickup_icon(self, f):
        """Where the "pick up" hand above a giant treasure is, or None."""
        _, score, _, at = cv2.minMaxLoc(cv2.matchTemplate(f[20:330, 300:660], self.pickup, cv2.TM_CCOEFF_NORMED))
        h, w = self.pickup.shape[:2]
        return (300 + at[0] + w // 2, 20 + at[1] + h // 2) if score > .8 else None

    def pick_up(self, hand):
        """A giant treasure is out: tap the hand above it until we have it. True once it's ours.

        They are very rare, so if it doesn't work this stops right there instead of walking away from it.
        """
        log("  GIANT TREASURE, tapping the pick-up hand")
        self.log.event("giant")
        end, tapped, gone, shown = time.time() + 30, 0, None, 0
        while time.time() < end:
            f = self.e.shot()
            hand = self.pickup_icon(f)
            if time.time() - shown > 1:    # nobody has seen yet what comes next: keep pictures of it
                shown = time.time()
                self.log.event("giant-after", lead_up=False)
            if self.card_visible(f):
                self.collect()
                return True
            if hand:
                gone = None
                if time.time() - tapped > 1.5:
                    self.e.tap(hand)
                    tapped = time.time()
            elif not self.hud_visible(f):
                time.sleep(1)              # the reward screen, without a card first, unless it was just a flash
                f = self.e.shot()
                if not self.card_visible(f) and not self.hud_visible(f):
                    self.collect()
                    return True
            else:
                gone = gone or time.time()
                if time.time() - gone > 8:
                    log("  the hand is gone but no reward came (somebody else got it?)")
                    self.log.event("giant-gone")
                    return False
            time.sleep(.1)
        self.log.event("giant-stopped")
        raise Stop("Giant treasure: tapping the hand doesn't pick it up. Please pick it up yourself, then start again")

    def dig(self):
        """Dig for as long as the signal stays red; rare items can take many digs.

        The signal holds steady between digs and drops the moment the treasure is out, a second or two
        before the reward card. If no card comes, it digs a few more times. A giant treasure has to be picked
        up instead (see pick_up), and digging again makes the game say it's the wrong spot. Returns the number of digs, 0 if it was still red after max_digs,
        -1 if a speech bubble says this is the wrong spot, or None if the signal went away without a reward.
        """
        end = time.time() + 7              # let a bubble from an earlier dig fade first
        while self.bubble_visible(self.e.shot()) and time.time() < end:
            time.sleep(.3)
        n = extra = 0
        lost = None                        # since when the signal isn't red any more
        while n < self.a.max_digs or lost:
            if lost and time.time() - lost > 3 * (extra + 1):
                if not self.hud_visible(self.e.shot()):    # a reward screen without a card (picked up by hand)
                    self.collect()
                    return n
                if extra >= 4:
                    return None
                self.log.event("extra-dig", lead_up=False)
                log("  no card yet, digging once more")
                self.e.tap(DIG_BTN)
                extra += 1
                n += 1
                self.state["digs"] += 1
            elif not lost:
                self.e.tap(DIG_BTN)
                n += 1
                self.state["digs"] += 1
                if n % 10 == 0:
                    log("  %d digs and still red, carrying on" % n)
            end = time.time() + self.rng.integers(low=500, high=900, size=1)[0] / 1000.0
            while time.time() < end:
                f = self.e.shot()
                if self.card_visible(f):
                    self.collect()
                    return n
                hand = self.pickup_icon(f)
                if hand:                   # before anything else: a bubble doesn't matter now
                    return n if self.pick_up(hand) else None
                if self.repair_if_asked(f):
                    n -= 1                 # that tap opened the dialog, it wasn't a dig
                    self.state["digs"] -= 1
                    break
                if self.level() == "R":
                    lost = None
                elif not lost:
                    lost = time.time()
                if self.bubble_visible(f):
                    return None if lost else -1
        return 0

    def collect(self):
        self.state["rewards"] += 1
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
                    path = os.path.join(OUT, "rewards", time.strftime("%Y%m%d-%H%M%S-") + "ld%d.jpg" % self.e.index)
                    cv2.imwrite(path, f, [cv2.IMWRITE_JPEG_QUALITY, 80])
                    tier = reward_tier(f)
                    self.state["tiers"][tier] = self.state["tiers"].get(tier, 0) + 1
                    self.state["last_reward"] = path
                    saved = True
                self.e.tap(CONTINUE)
                time.sleep(.9)
        raise Stop("Unexpected screen after the reward")

    def run(self):
        log_listeners().append(self.log.line)
        self.e.on_frame = self.log.frame
        try:
            self._run()
        except BaseException as e:         # also when the user stops it: there may have been a reason
            log("run ended: %s" % (e or type(e).__name__))
            self.log.event("stopped")
            log("log and pictures are in", self.log.dir)
            raise
        finally:
            log("totals:", {k: v for k, v in self.state.items() if k not in ("signal", "last_reward")})
            self.e.on_frame = None
            log_listeners().remove(self.log.line)

    def _run(self):
        self.connect_memory()
        self.locate_on_map()
        self.connect_position()
        self.calibrate()
        if self.due_elsewhere():
            self.switch_area()
        elif self.outside():
            self.go_back()
        wrong = 0                          # "no signal" bubbles in a row
        stuck = drifts = fails = moves = blocked = chase = 0
        t0 = time.time()
        while not self.a.max_rewards or self.state["rewards"] < self.a.max_rewards:
            c = self.read()
            q = self.probe()
            self.state["signal"] = c
            log("at (%.1f,%.1f) signal %s" % (q[0], q[1], {"R": "RED", "B": "blue", "Y": "yellow", ".": "none"}[c]))
            if self.where and self.fiddling(c, q) and not self.avoided(q):
                self.observe(c)
                chase += 1
                self.run_in()
                if chase < 35:
                    continue
            if c == "." and self.due_elsewhere():
                self.switch_area()
                moves = chase = stuck = 0
                continue
            if c == "R" and not (self.zone[0] - 10 < q[0] < self.zone[2] + 10 and self.zone[1] - 10 < q[1] < self.zone[3] + 10):
                log("  outside the area, not digging")
                c, self.since_fix = "X", 99
            if c == "R":
                if self.a.dry_run:
                    log("Red spot found (dry run, not digging).")
                    return
                n = self.dig()
                if n == -1:
                    log("  'no signal' bubble: wrong spot, searching on")
                    self.log.event("wrong-spot")
                    self.p[np.hypot(self.gx - q[0], self.gy - q[1]) < R_RED] *= .02
                    self.p /= self.p.sum()
                    wrong += 1
                    self.state["wrong"] += 1
                    if wrong >= 4:
                        raise Stop("4 wrong spots in a row, stopping to save the shovel")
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
                wrong = moves = 0
                if n is None and self.level() in "YB":
                    log("  the swing moved us out of the red, going back for it")
                    self.log.event("slipped")
                    continue               # keep what we know about where it is
                chase = 0
                self.reset()
                if n:
                    fails, digs = 0, self.state["rewards"]
                    log("*** reward #%d after %d dig(s) (%.1f min, %.0f s each)" % (digs, n, (time.time() - t0) / 60, (time.time() - t0) / digs))
                elif n is None:
                    log("  the signal went away without a reward (somebody else got it?), moving on")
                    self.log.event("signal-gone")
                else:
                    fails += 1
                    log("  no reward after %d digs, moving on" % self.a.max_digs)
                    self.log.event("no-reward")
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
            if self.where:                 # always knows where we are
                stuck = stuck + 1 if blocked else 0
                if stuck == 2:             # something is in the way: go around it, or leave this one
                    icon, home = AREAS[self.area]["icon"], AREAS[1]["icon"]
                    log("  going around it")
                    if self.walker.go(goal + ((icon[0] - home[0]) * UNIT, (home[1] - icon[1]) * UNIT), near=6, limit=12):
                        stuck = blocked = 0
                        continue
                    self.locate()
                    self.avoid.append((goal[0], goal[1], time.time() + 180))
                    self.reset()
                if stuck >= 5:             # a menu in the way? Stops if the map doesn't open
                    log("  can't move, checking the screen")
                    self.log.event("stuck")
                    self.locate_on_map()
                    self.calibrate()
                    stuck = blocked = 0
                if self.outside():
                    self.go_back()
                    continue
            elif c == "X" or blocked or self.since_fix >= 8 or self.walked > (40 if AREAS[self.area]["cliff"] and self.pos[0] > self.zone[2] - 16 else FIX_EVERY):
                # (sooner near the cliff in the east: falling off it means a minute of walking back)
                guess, trusted = self.pos, c != "X" and not blocked
                self.locate()
                drift = np.hypot(*(self.pos - guess))
                if self.outside():
                    self.go_back()
                    continue
                if trusted and drift > 12:
                    drifts += 1
                    log("  drifted: thought (%.0f,%.0f), map says (%.0f,%.0f)" % (guess[0], guess[1], self.pos[0], self.pos[1]))
                    if drift > 25 or drifts >= 2:      # maybe the camera was turned
                        self.calibrate()
                        drifts = 0
                    self.reset()
                elif trusted:
                    drifts = 0
            goal = self.next_goal()
            blocked = self.walk_to(goal)
            if blocked:                    # don't aim there again for now
                log("  blocked on the way to (%.0f,%.0f)" % tuple(goal))
                self.log.event("blocked", lead_up=False, gap=30)
                self.p[np.hypot(self.gx - goal[0], self.gy - goal[1]) < 6] *= .05
                self.p /= self.p.sum()
            moves += 1
            if moves > 150 and self.in_burst():        # there must be something: start the search afresh
                moves = 0
                self.reset()
            elif moves > 150:
                log("nothing found in 150 moves, resting 30 s before searching again")
                self.log.event("nothing-found", lead_up=False)
                moves = 0
                self.reset()
                for _ in range(30):
                    if self.due_elsewhere():
                        break
                    time.sleep(1)
                    self.e.shot()          # raises if the user pressed Stop


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", type=int, default=2, help="LDPlayer index (LDPlayer-2 = 2)")
    ap.add_argument("--max-rewards", type=int, default=0, help="stop after this many rewards (0 = no limit)")
    ap.add_argument("--max-digs", type=int, default=100, help="give up on a spot that is still red after this many digs")
    ap.add_argument("--no-repair", action="store_true", help="stop when the shovel breaks instead of paying for a repair")
    ap.add_argument("--stay", action="store_true", help="stay in this area instead of following the treasures")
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

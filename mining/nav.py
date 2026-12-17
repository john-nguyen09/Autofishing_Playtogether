"""Walks anywhere in the village, around obstacles, using the position from memory.

Positions here are "village" positions: map px from the dig icon of area 1 (y down). The village is a grid
of cells that are known to be free (we have walked there), known to be blocked (we bumped into something),
or unknown. Routes prefer free cells, and every walk adds to what is known:
    assets/walkmap.json    what came with the program
    output/walkmap.json    the same plus everything learned since
"""
import heapq, json, math, os, threading, time
import numpy as np

CELL = 6
FREE, BLOCKED = -1, 1
_lock = threading.Lock()                   # several windows share the map


def wrap(a):
    """An angle in radians as -pi..pi."""
    return (a + math.pi) % (2 * math.pi) - math.pi


class WalkMap:
    def __init__(self, shipped, learned):
        self.file, self.cells = learned, {}
        for f in (learned, shipped):
            if os.path.exists(f):
                with open(f) as h:
                    d = json.load(h)
                self.cells = {tuple(c): v for v, k in ((FREE, "free"), (BLOCKED, "blocked")) for c in d[k]}
                break

    @staticmethod
    def cell(p):
        return int(math.floor(p[0] / CELL)), int(math.floor(p[1] / CELL))

    @staticmethod
    def middle(c):
        return np.array([(c[0] + .5) * CELL, (c[1] + .5) * CELL])

    def save(self):
        with _lock:
            out = {k: sorted(c for c, v in list(self.cells.items()) if v == w) for w, k in ((FREE, "free"), (BLOCKED, "blocked"))}
            with open(self.file + ".tmp", "w") as h:
                json.dump(out, h)
            os.replace(self.file + ".tmp", self.file)

    def walked(self, a, b):
        """We got from a to b in a straight line."""
        n = int(np.hypot(*(b - a)) / 3) + 1
        for i in range(n + 1):
            self.cells[self.cell(a + (b - a) * i / n)] = FREE

    def bumped(self, p, v, sure):
        """Something stopped us at p while walking in direction v. sure: not just once, so even if it was free before."""
        for d in (6, 10):
            c = self.cell(p + v * d)
            if c != self.cell(p) and (sure or self.cells.get(c) != FREE):
                self.cells[c] = BLOCKED

    def clear(self, a, b):
        n = int(np.hypot(*(b - a)) / 3) + 1
        return all(self.cells.get(self.cell(a + (b - a) * i / n), 0) != BLOCKED for i in range(n + 1))

    def route(self, a, b):
        """Cells from a to b, or None."""
        a, b = self.cell(a), self.cell(b)
        known, queue, cost, back = self.cells, [(0, a)], {a: 0}, {}
        while queue:
            _, u = heapq.heappop(queue)
            if u == b:
                r = [b]
                while r[-1] != a:
                    r.append(back[r[-1]])
                return r[::-1]
            if len(cost) > 60000:
                break
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                c = u[0] + dx, u[1] + dy
                k = known.get(c, 0)
                if k == BLOCKED and c != b:
                    continue
                g = cost[u] + math.hypot(dx, dy) * (1 if k == FREE else 2)
                if g < cost.get(c, 1e9):
                    cost[c], back[c] = g, u
                    heapq.heappush(queue, (g + math.hypot(c[0] - b[0], c[1] - b[1]), c))
        return None


_maps = {}


def shared(shipped, learned):
    """The one map every window in this program uses."""
    with _lock:
        if learned not in _maps:
            _maps[learned] = WalkMap(shipped, learned)
        return _maps[learned]


class Walker:
    """Walks one character. m is the Miner: for its joystick, position and camera direction."""

    def __init__(self, m, walkmap, log):
        self.m, self.map, self.log = m, walkmap, log

    def go(self, goal, near=8, limit=240, show=None):
        """Walk to a village position. True if we got there."""
        m, e = self.m, self.m.e
        goal = np.array(goal, float)
        end, held, stuck, turned = time.time() + limit, False, 0, []
        try:
            while time.time() < end:
                e.check()
                p = m.village()
                if p is None:
                    return False
                if np.hypot(*(goal - p)) < near:
                    return True
                r = self.map.route(p, goal)
                if r is None:              # walled in by our own notes: forget the ones around here
                    c = self.map.cell(p)
                    near_by = [k for k, v in list(self.map.cells.items()) if v == BLOCKED and max(abs(k[0] - c[0]), abs(k[1] - c[1])) < 12]
                    if not near_by:
                        return False
                    for k in near_by:
                        self.map.cells.pop(k, None)
                    continue
                aim = self.map.middle(r[min(1, len(r) - 1)]) if len(r) > 1 else goal
                for c in r[2:12]:          # look ahead as far as the straight line is clear
                    if not self.map.clear(p, self.map.middle(c)):
                        break
                    aim = self.map.middle(c)
                v = aim - p
                v = v / max(np.hypot(*v), .1)
                if stuck and stuck % 4 == 0:           # wedged: shake loose in a random direction
                    a = m.rng.uniform(0, 2 * math.pi)
                    v = np.array([math.cos(a), math.sin(a)])
                d = m.to_screen(v)
                m.face = d
                if held:
                    e.steer(d)
                else:
                    e.stick(d)
                    held = True
                    time.sleep(.2)
                p, t = m.village(), time.time()
                time.sleep(.25)
                q = m.village()
                if p is None or q is None:
                    return False
                if show:
                    show(q)
                step = q - p
                free = np.hypot(*step) / (m.speed * (time.time() - t))     # 1: nothing in the way
                if np.hypot(*step) > 150:              # the game put us somewhere else
                    continue
                if free < .35:
                    stuck += 1
                    self.map.bumped(q, v, stuck >= 3)
                    e.release()
                    held = False
                    continue
                stuck = 0
                self.map.walked(p, q)
                off = wrap(math.atan2(step[1], step[0]) - math.atan2(v[1], v[0]))
                # along a wall we would be slower: full speed in another direction means the camera was turned
                turned = turned + [off] if not m.knows_yaw and free > .88 and abs(off) > math.radians(12) else []
                if len(turned) >= 2 and abs(wrap(turned[-1] - turned[-2])) < math.radians(12):
                    m.yaw = wrap(m.yaw + turned[-1])
                    if abs(turned[-1]) > math.radians(25):
                        self.log("  the camera was turned, now yaw %.0f deg" % math.degrees(m.yaw))
                    turned = []
            return False
        finally:
            e.release()
            self.map.save()

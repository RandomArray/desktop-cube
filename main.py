"""Desktop Cube: a ridiculous, click-through 3D cube that lives on your desktop.

It runs itself, wandering through every style, behavior and trick at random.
Hold Ctrl and grab it to throw it around. The tray icon has a menu.
"""
import argparse
import ctypes
import itertools
import math
import random
import signal
import sys
import threading
import time
import traceback
from collections import deque

import mss
import numpy as np
import OpenGL

OpenGL.ERROR_CHECKING = False  # a glGetError per call is far too slow for this
from OpenGL import GL  # noqa: E402
from PyQt6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PyQt6.QtOpenGLWidgets import QOpenGLWidget  # noqa: E402

import shaders  # noqa: E402

WINDOWS = sys.platform == "win32"
STYLES = ["glass", "neon", "plasma", "galaxy", "hologram", "disco", "negative"]
SEE_THROUGH = {"neon", "hologram"}               # draw back faces too
USES_DESKTOP = {"glass", "disco", "negative"}    # need the pixels behind the cube
BEHAVIORS = {
    "roam": "Roam (dashes, orbits, teleports)",
    "drift": "Drift and bounce",
    "gravity": "Gravity (tumbles and hops)",
    "follow": "Follow the cursor",
    "shy": "Shy (runs from the cursor)",
}
WILDNESS = {"chill": 1.0, "wild": 1.7, "unhinged": 2.5}    # scales speed, mischief and effects
MOVES = ["explode", "teleport", "blink", "split", "aim", "restyle", "storm", "slam", "fireworks", "vortex"]
MAX_CUBES = 5
MAX_SWARM = 10          # including the little ones a cube splits into
MAX_SPARKS = 4000
MIN_SIZE, MAX_SIZE = 60, 420
CRUISE = 330.0          # px/s that a drifting cube settles to
SHUFFLE_EVERY = 6       # bounces between style changes
WARP_TIME = 1.1         # seconds from entering one portal to closing the other
CORNER_WINDOW = 0.12    # both walls hit within this many seconds = corner!

# Unit cube: 8 corners, 6 faces (outward normal), 12 edges with adjacent faces.
CORNERS = np.array(list(itertools.product((-1, 1), repeat=3)), dtype=float)
NORMALS = np.array([(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)], dtype=float)
EDGES = [(a, b) for a in range(8) for b in range(a + 1, 8) if np.abs(CORNERS[a] - CORNERS[b]).sum() == 2]
EDGE_FACES = [[f for f in range(6) if CORNERS[a] @ NORMALS[f] > 0 and CORNERS[b] @ NORMALS[f] > 0]
              for a, b in EDGES]
CELLS = np.array(list(itertools.product((-1, 0, 1), repeat=3)), dtype=float) * (2 / 3)


def cube_mesh():
    out = []
    for n in NORMALS:
        u = np.roll(n, 1)
        v = np.cross(n, u)  # u x v = n, so triangles wind counter-clockwise
        for a, b in ((-1, -1), (1, -1), (1, 1), (-1, -1), (1, 1), (-1, 1)):
            out.append(np.concatenate([n + a * u + b * v, n]))
    return np.array(out, dtype=np.float32)


def rotation(vec):
    """Rotation matrix for a rotation vector (axis * angle)."""
    angle = float(np.linalg.norm(vec))
    if angle < 1e-9:
        return np.eye(3)
    x, y, z = vec / angle
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * (k @ k)


def hue_rgb(h):
    h = np.asarray(h, dtype=float)[..., None]
    return 0.5 + 0.5 * np.cos(2 * math.pi * (h + np.array([0.0, 0.67, 0.33])))


def smooth(a, b, x):
    x = max(0.0, min(1.0, (x - a) / (b - a)))
    return x * x * (3 - 2 * x)


class Screen:
    """A monitor's rectangle in physical desktop pixels."""

    def __init__(self, x, y, w, h):
        self.lo = np.array([x, y], dtype=float)
        self.hi = self.lo + (w, h)

    def distance(self, p):
        return float(np.linalg.norm(p - np.clip(p, self.lo, self.hi)))

    def spot(self, margin):
        """A random point at least `margin` from the edges."""
        m = np.minimum(margin, (self.hi - self.lo) / 2)
        return np.random.uniform(self.lo + m, self.hi - m + 0.01)


class Cube:
    """One cube. Position is its centre in physical pixels, y pointing down."""

    def __init__(self, pos, size, style):
        self.size, self.style = size, style
        self.pos = np.array(pos, dtype=float)
        self.scale = 1.0            # shrinks to nothing inside a portal
        self.warp = None            # {"t", "src", "dst"} while teleporting
        self.plan = ("bounce", None, 0.0)   # what a roaming cube is up to, and until when
        self.hovered = 0.0          # seconds the cursor has rested on it
        self.last_swat = -9.0
        self.blinks = 0             # further teleports still to come in this chain
        self.part, self.dies = 1.0, None    # a mini is a fraction of full size and short-lived
        self.trail = deque(maxlen=13)       # recent (position, corner offsets) for ghosts
        a = random.choice((1, 3, 5, 7)) * math.pi / 4 + random.uniform(-0.35, 0.35)
        self.vel = CRUISE * np.array([math.cos(a), math.sin(a)])
        self.rot = rotation(np.random.uniform(-3, 3, 3))
        self.spin = np.random.uniform(-1.2, 1.2, 3)
        self.hue = random.random()
        self.flash = 0.0
        self.squash, self.squash_vel, self.squash_dir = 0.0, 0.0, np.array([1.0, 0.0])
        self.boom = None            # explosion clock, seconds
        self.cell_axes = np.random.normal(size=(27, 3))
        self.last_hit = [-9.0, -9.0]
        self.last_corner = -9.0
        self.bounces = 0
        self.aiming, self.aim_until = None, 0.0
        self.rested = 0.0
        self.grabbed = False

    @property
    def half(self):
        return self.size / 2 * max(self.scale, 0.02)

    @property
    def focal(self):
        return self.half * 7

    def squash_matrix(self):
        d, s = self.squash_dir, max(-0.4, min(0.4, self.squash))
        along = np.outer(d, d)
        m = along * (1 - s) + (np.eye(2) - along) * (1 + 0.6 * s)
        m[0, 1] *= -1               # screen y is down, cube space y is up
        m[1, 0] *= -1
        return m

    def outline(self):
        """The 8 corners as pixel offsets from the centre, exactly as drawn."""
        p = CORNERS @ self.rot.T * self.half
        xy = p[:, :2] * (self.focal / (self.focal - p[:, 2:])) @ self.squash_matrix().T
        return xy * (1, -1)

    def explode(self):
        if self.boom is None:
            self.boom = 0.0
            self.cell_axes = np.random.normal(size=(27, 3))
            self.cell_axes /= np.linalg.norm(self.cell_axes, axis=1, keepdims=True)
            self.flash = 1.0

    def cells(self):
        """(offset, rotation, cell, scale) of each visible piece, far to near."""
        if self.boom is None:
            return [(np.zeros(3), self.rot, np.zeros(3), 1.0)]
        u = self.boom / 1.9
        spread = 1 - (1 - u / 0.22) ** 3 if u < 0.22 else 0.5 + 0.5 * math.cos(math.pi * (u - 0.22) / 0.78)
        turn = 2 * math.pi * u * u * (3 - 2 * u)   # a full turn, so pieces land square
        out = []
        for i, cell in enumerate(CELLS):
            if not cell.any():
                continue
            push = 1 + spread * (1.3 + 0.7 * abs(self.cell_axes[i, 0]))
            off = self.rot @ (cell * push) * self.half
            out.append((off, self.rot @ rotation(self.cell_axes[i] * turn), cell, 1 / 3))
        out.sort(key=lambda c: c[0][2])
        return out


class Sparks:
    """A ring buffer of glowing particles, simulated with numpy."""

    def __init__(self):
        n = MAX_SPARKS
        self.pos, self.vel = np.zeros((n, 2)), np.zeros((n, 2))
        self.life, self.decay = np.zeros(n), np.ones(n)
        self.size, self.fall = np.zeros(n), np.zeros(n)
        self.color = np.zeros((n, 3))
        self.head = 0
        self.gain = 1.0             # scales how many each effect emits

    def emit(self, n, pos, vel, spread, hue, hue_range=0.08, life=1.0, size=16.0, fall=500.0):
        n = max(1, round(n * self.gain))
        i = (self.head + np.arange(n)) % MAX_SPARKS
        self.head = (self.head + n) % MAX_SPARKS
        a, r = np.random.uniform(0, 2 * math.pi, n), np.sqrt(np.random.uniform(0.02, 1, n)) * spread
        self.pos[i] = pos
        self.vel[i] = np.asarray(vel) + np.stack([np.cos(a), np.sin(a)], 1) * r[:, None]
        self.life[i] = 1
        self.decay[i] = 1 / (life * np.random.uniform(0.5, 1.3, n))
        self.size[i] = size * np.random.uniform(0.5, 1.4, n)
        self.fall[i] = fall
        self.color[i] = hue_rgb(hue + np.random.uniform(-hue_range, hue_range, n))

    def step(self, dt, floors):
        live = self.life > 0
        if not live.any():
            return
        self.life[live] -= self.decay[live] * dt
        self.vel[live] *= math.exp(-1.3 * dt)
        self.vel[live, 1] += self.fall[live] * dt
        self.pos[live] += self.vel[live] * dt
        for left, right, y in floors:
            hit = (live & (self.pos[:, 0] >= left) & (self.pos[:, 0] < right) & (self.vel[:, 1] > 0)
                   & (self.pos[:, 1] > y) & (self.pos[:, 1] < y + 80))
            self.vel[hit, 1] *= -0.5
            self.pos[hit, 1] = y

    def vertices(self):
        live = self.life > 0
        return np.concatenate([self.pos[live], self.life[live, None], self.size[live, None],
                               self.color[live]], 1).astype(np.float32)


class Bag:
    """Deals its items in random order, and every one of them before any repeats."""

    def __init__(self, *items):
        self.items, self.left = items, []

    def draw(self):
        if not self.left:
            self.left = random.sample(self.items, len(self.items))
        return self.left.pop()


class World:
    """All the simulation; knows nothing about windows or OpenGL."""

    def __init__(self, screens, size, count, style, behavior, shuffle, wildness="wild"):
        self.size = size
        self.set_screens(screens)
        self.style, self.behavior, self.shuffle = style, behavior, shuffle
        self.time = 0.0
        self.sparks = Sparks()
        self.set_wildness(wildness)
        self.bolts = []             # [from, to, age, duration, hue, seed]
        self.rings = []             # [pos, age, duration, radius, hue, power]
        self.fireworks = []         # (launch time, screen)
        self.playful = True         # react to the mouse without Ctrl
        self.magnet = False         # Ctrl+Shift held: everything orbits the cursor
        self.corners = 0
        self.cursor = np.array([-9999.0, -9999.0])
        self.cursor_speed = np.zeros(2)
        self.cursor_trail = deque(maxlen=6)
        self.cubes = []
        # Autopilot: a new scene every so often, with special moves in between.
        self.auto, self.pins, self.dpr = False, set(), 1.0
        self.struggling = False     # frames are slow, so go easy on the crowd scenes
        self.next_scene, self.next_move, self.moved_at = 0.0, 4.0, -99.0
        self.theme, self.vortex, self.target_size = None, None, None
        self.behavior_bag = Bag("roam", "roam", "gravity", "drift", "shy", "follow")
        self.wildness_bag = Bag("chill", "wild", "wild", "unhinged")
        self.style_bag, self.count_bag = Bag(*STYLES), Bag(1, 2, 2, 3, 3, 4, 5)
        self.move_bag = Bag(*MOVES)
        self.set_count(count)

    # -- geography -------------------------------------------------------
    def set_screens(self, screens):
        """Work out where the solid edges are: a side shared by two screens is open."""
        self.screens = screens
        self.corners_at, self.floors = [], []
        for s in screens:
            for sx, sy in itertools.product((0, 1), repeat=2):
                p = np.array([(s.lo, s.hi)[sx][0], (s.lo, s.hi)[sy][1]])
                way = np.array([sx, sy]) * 2.0 - 1
                beyond = (p + way * (8, -8), p + way * (-8, 8))
                if not any(n.distance(q) == 0 for n in screens for q in beyond):
                    self.corners_at.append((p, way))
            if not any(n.distance(np.array([(s.lo[0] + s.hi[0]) / 2, s.hi[1] + 8])) == 0 for n in screens):
                self.floors.append((s.lo[0], s.hi[0], s.hi[1]))

    def screen_at(self, p):
        return min(self.screens, key=lambda s: s.distance(p))

    def other_screen(self, p):
        here = self.screen_at(p)
        return random.choice([s for s in self.screens if s is not here] or [here])

    def bounds(self, pos, pts):
        """The box a cube may occupy now, reaching into any screen it fits through to."""
        s = self.screen_at(pos)
        lo, hi = s.lo.copy(), s.hi.copy()
        near, far = pos + pts.min(0), pos + pts.max(0)
        for n in self.screens:
            for axis in (0, 1):
                o = 1 - axis
                if n is s or near[o] < n.lo[o] - 40 or far[o] > n.hi[o] + 40:
                    continue
                if abs(n.hi[axis] - s.lo[axis]) <= 2:
                    lo[axis], through = n.lo[axis], near[axis] < s.lo[axis]
                elif abs(n.lo[axis] - s.hi[axis]) <= 2:
                    hi[axis], through = n.hi[axis], far[axis] > s.hi[axis]
                else:
                    continue
                if through:         # in the doorway: respect both screens' edges
                    lo[o], hi[o] = max(lo[o], n.lo[o]), min(hi[o], n.hi[o])
        return lo, hi

    # -- commands --------------------------------------------------------
    def set_count(self, n):
        self.count = n
        minis = [c for c in self.cubes if c.dies][:MAX_SWARM - n]
        full = [c for c in self.cubes if not c.dies]
        for c in full[n:]:
            self.ring(c.pos, c.size * 2.5, c.hue)
            self.sparks.emit(90, c.pos, c.vel * 0.3, 700, c.hue, 0.2, 1.1, 16)
        del full[n:]
        while len(full) < n:
            style = random.choice(STYLES) if full and self.mixing else self.style
            c = Cube(random.choice(self.screens).spot(self.size * 1.2), self.size, style)
            if self.time:                   # latecomers arrive through a portal
                c.warp, c.scale = {"t": 0.3, "src": c.pos.copy(), "dst": c.pos.copy()}, 0.0
            full.append(c)
        self.cubes = full + minis       # full-size cubes keep the first texture slots

    @property
    def mixing(self):
        """Whether cubes may change style on their own."""
        return self.shuffle and self.theme is None

    # -- autopilot -------------------------------------------------------
    def pin(self, what, value):
        """Hold one setting still, or hand it back to the autopilot with "auto"."""
        if value == "auto":
            self.pins.discard(what)
            self.auto, self.next_scene = True, 0.0
            self.shuffle = self.shuffle or what == "style"
            return
        self.pins.add(what)
        if what == "behavior":
            self.behavior = value
        else:
            {"style": self.set_style, "wildness": self.set_wildness,
             "count": self.set_count, "size": self.set_size}[what](value)

    def autopilot(self, dt):
        if self.target_size:            # grow and shrink smoothly between scenes
            size = self.size + (self.target_size - self.size) * min(1, 2.5 * dt)
            if abs(size - self.target_size) < 0.5:
                size, self.target_size = self.target_size, None
            self.resize(size)
        if not self.auto or any(c.grabbed for c in self.cubes):
            return
        if self.time >= self.next_scene:
            self.new_scene()
        if self.time >= self.next_move:
            self.perform(self.move_bag.draw())
            self.next_move = self.time + random.uniform(5, 10) / math.sqrt(self.wild)

    def new_scene(self):
        """Re-deal everything that is not pinned."""
        self.next_scene = self.time + random.uniform(14, 26)
        if "wildness" not in self.pins:
            self.set_wildness(self.wildness_bag.draw())
        if "behavior" not in self.pins:
            self.behavior = self.behavior_bag.draw()
            if self.behavior == "follow" and self.time - self.moved_at > 10:
                self.behavior = "roam"          # nobody is there to follow
            for c in self.cubes:
                c.plan, c.rested = ("bounce", None, self.time), 0.0
        if "style" not in self.pins:
            self.theme = self.style_bag.draw() if random.random() < 0.4 else None
            self.style = self.theme or self.style_bag.draw()
            for c in self.cubes:
                self.restyle(c, self.theme or random.choice(STYLES))
        if "count" not in self.pins:
            self.set_count(min(self.count_bag.draw(), 3 if self.struggling else MAX_CUBES))
        if "size" not in self.pins:
            self.target_size = random.uniform(90, 175 if self.count > 3 else 270) * self.dpr

    def perform(self, move):
        full = [c for c in self.cubes if not c.dies]
        if move in ("explode", "teleport", "split", "aim"):
            getattr(self, move)()
        elif move == "blink":
            for c in full:
                c.blinks = random.randint(2, 4)
                self.teleport(c)
        elif move == "restyle" and self.shuffle:
            self.theme = None
            for c in self.cubes:
                self.restyle(c, random.choice([s for s in STYLES if s != c.style]))
        elif move == "storm":
            for c in full:
                here = self.screen_at(c.pos)
                self.bolt((c.pos[0] + random.uniform(-200, 200), here.lo[1]), c.pos, c.hue, 0.6)
                c.flash = max(c.flash, 0.7)
                c.vel[1] += 500
        elif move == "slam":
            for c in full:
                if not c.warp:
                    c.aiming = None
                    c.plan = ("slam", np.array([c.pos[0], self.screen_at(c.pos).lo[1] + c.size]), self.time + 2.5)
        elif move == "fireworks":
            self.fireworks += [(self.time + 0.3 * i, random.choice(self.screens)) for i in range(10)]
        elif move == "vortex":
            here = random.choice(self.screens)
            self.vortex = ((here.lo + here.hi) / 2, self.time + 5)

    def set_wildness(self, name):
        self.wildness, self.wild = name, WILDNESS[name]
        self.sparks.gain = 0.6 + 0.4 * self.wild

    def split(self, c=None):
        """Burst into a swarm of short-lived little cubes."""
        for c in [c] if c else [c for c in self.cubes if not c.dies]:
            for _ in range(min(random.randint(3, 4), (6 if self.struggling else MAX_SWARM) - len(self.cubes))):
                a = random.uniform(0, 2 * math.pi)
                mini = Cube(c.pos + np.array([math.cos(a), math.sin(a)]) * c.size * 0.6, self.size * 0.42,
                            random.choice(STYLES) if self.mixing else c.style)
                mini.part, mini.dies = 0.42, self.time + random.uniform(5, 9)
                mini.vel = np.array([math.cos(a), math.sin(a)]) * 700 * self.wild
                mini.plan = ("bounce", None, self.time + random.uniform(0.6, 1.6))
                self.cubes.append(mini)
            c.flash = 1.0
            self.ring(c.pos, c.size * 3, c.hue)
            self.sparks.emit(80, c.pos, (0, 0), 900, c.hue, 0.3, 1.0, 16)

    def bolt(self, a, b, hue, duration=0.35):
        if len(self.bolts) < 8:
            self.bolts.append([np.array(a), np.array(b), 0.0, duration, hue, random.uniform(0, 99)])

    def slam_down(self, c, at):
        """The landing of a slam: everything nearby gets thrown in the air."""
        here = self.screen_at(c.pos)
        c.plan = ("bounce", None, self.time + 1.5)
        c.vel[1] = -abs(c.vel[1]) * 0.45
        for i in range(3):
            self.ring(at, c.size * (4 + 2.5 * i), c.hue + i * 0.2, 1.0, 0.7 + 0.3 * i)
        self.sparks.emit(220, at, (0, -650), 900, c.hue, 0.2, 1.5, 18, 1100)
        for side in (-1, 1):
            self.bolt(at, np.clip(at + (side * random.uniform(350, 700), -random.uniform(40, 260)),
                                  here.lo, here.hi), c.hue + 0.1, 0.5)
        for o in self.cubes:
            gap = float(np.linalg.norm(o.pos - at))
            if o is not c and not o.warp and gap < 1300:
                o.vel[1] -= 1700 * (1 - gap / 1300)
                o.spin = np.random.uniform(-8, 8, 3)

    def set_size(self, size):
        self.target_size = None
        self.resize(max(MIN_SIZE, min(MAX_SIZE, size)))

    def resize(self, size):
        self.size = size
        for c in self.cubes:
            c.size = self.size * c.part

    def set_style(self, style):
        self.style, self.shuffle, self.theme = style, False, None
        for c in self.cubes:
            self.restyle(c, style)

    def next_style(self):
        for c in self.cubes:
            self.restyle(c, STYLES[(STYLES.index(c.style) + 1) % len(STYLES)])

    def restyle(self, c, style):
        c.style, c.flash = style, 1.0
        self.ring(c.pos, c.size * 2.2, c.hue, 0.8)

    def ring(self, pos, radius, hue, power=1.0, duration=0.8):
        self.rings = self.rings[-11:] + [[np.array(pos), 0.0, duration, radius * (0.7 + 0.3 * self.wild), hue, power]]

    def explode(self, c=None):
        for c in [c] if c else self.cubes:
            c.explode()
            self.ring(c.pos, c.size * 4, c.hue, 1.0, 1.0)
            self.sparks.emit(140, c.pos, c.vel * 0.3, 1100, c.hue, 0.15, 1.3, 18)

    def aim(self):
        for c in self.cubes:
            if self.corners_at and c.warp is None:
                heading = c.vel / max(float(np.linalg.norm(c.vel)), 1.0)
                c.aiming = max(self.corners_at, key=lambda k: float((k[0] - c.pos) @ heading)
                               - 0.4 * float(np.linalg.norm(k[0] - c.pos)))
                c.aim_until, c.rested = self.time + 6, 0.0

    def teleport(self, c=None, screen=None):
        """Dive into a portal here and pop out somewhere else, usually another screen."""
        for c in [c] if c else self.cubes:
            if c.warp or c.grabbed:
                continue
            where = screen or (self.other_screen(c.pos) if random.random() < 0.75 else random.choice(self.screens))
            spots = [where.spot(c.size * 1.2) for _ in range(12)]
            avoid = [self.cursor, c.pos] + [o.pos for o in self.cubes if o is not c]
            dst = max(spots, key=lambda p: min(min(float(np.linalg.norm(p - a)), 700) for a in avoid))
            c.warp, c.aiming, c.hovered = {"t": 0.0, "src": c.pos.copy(), "dst": dst}, None, 0.0
            self.sparks.emit(40, c.pos, (0, 0), 260, c.hue, 0.2, 0.6, 13, 0)

    def celebrate(self, c, corner):
        self.corners += 1
        c.last_corner = self.time
        c.aiming = None
        c.explode()
        here = self.screen_at(corner)
        for i in range(3):
            self.ring(corner, c.size * (5 + 3 * i), c.hue + i * 0.33, 1.0, 1.1 + 0.4 * i)
        self.sparks.emit(260, corner, ((here.lo + here.hi) / 2 - corner) * 0.7, 900, 0, 0.5, 2.0, 20, 420)
        self.fireworks += [(self.time + 0.25 + 0.28 * i, here) for i in range(9)]

    # -- simulation ------------------------------------------------------
    def step(self, dt):
        dt = min(dt, 0.05)          # do not teleport after sleep or a stall
        self.time += dt
        steps = max(1, math.ceil(dt / 0.009))
        for _ in range(steps):
            for c in self.cubes:
                self.move(c, dt / steps)
            self.collide()
            for c in self.cubes:
                self.walls(c, 0)
                if c.warp and c.warp["t"] < 0.5:
                    continue
                pts = c.outline()   # an impact changes the squash, so settle it inside again
                lo, hi = self.bounds(c.pos, pts)
                c.pos = np.clip(c.pos, lo - pts.min(0), hi - pts.max(0))
        self.autopilot(dt)
        self.mouse_play(dt)
        for c in self.cubes:
            if c.warp:
                self.warp(c, dt)
            c.hue = (c.hue + 0.035 * dt) % 1
            c.flash *= math.exp(-5 * dt)
            if c.boom is not None:
                c.boom += dt
                if c.boom >= 1.9:
                    c.boom = None
                    c.flash = 0.6
                    self.ring(c.pos, c.size * 1.8, c.hue, 0.7)
            speed = np.linalg.norm(c.vel)
            if random.random() < speed * dt / 14:       # comet tail
                at = c.pos + np.random.normal(size=2) * c.half * 0.45
                self.sparks.emit(min(6, 1 + int(speed / 500)), at, c.vel * 0.15, 40, c.hue, 0.1, 0.9, 11, 60)
        for f in [f for f in self.fireworks if f[0] <= self.time]:
            self.fireworks.remove(f)
            lo, hi = f[1].lo, f[1].hi
            at = lo + (hi - lo) * (random.uniform(0.12, 0.88), random.uniform(0.12, 0.6))
            hue = random.random()
            self.sparks.emit(130, at, (0, -60), 620, hue, 0.07, 1.6, 20, 260)
            self.ring(at, 260, hue, 0.8)
        self.sparks.step(dt, self.floors)
        self.crackle(dt)
        for c in self.cubes:
            c.trail.append((c.pos.copy(), c.outline()))
        for c in [c for c in self.cubes if c.dies and self.time > c.dies and not c.grabbed and not c.warp]:
            self.cubes.remove(c)
            self.ring(c.pos, c.size * 2.5, c.hue, 0.8)
            self.sparks.emit(45, c.pos, c.vel * 0.3, 450, c.hue, 0.2, 0.9, 13)
        for r in self.rings:
            r[1] += dt / r[2]
        self.rings = [r for r in self.rings if r[1] < 1]

    def crackle(self, dt):
        """Lightning jumps between cubes that pass near each other."""
        for b in self.bolts:
            b[2] += dt / b[3]
        self.bolts = [b for b in self.bolts if b[2] < 1]
        if self.wild > 1 and random.random() < self.wild * dt:      # a couple a second at most
            near = [(a, b) for a, b in itertools.combinations(self.cubes, 2) if not a.warp and not b.warp
                    and a.size < np.linalg.norm(a.pos - b.pos) < 800]
            if near:
                a, b = random.choice(near)
                self.bolt(a.pos, b.pos, (a.hue + b.hue) / 2)
                a.flash, b.flash = max(a.flash, 0.4), max(b.flash, 0.4)

    def warp(self, c, dt):
        w = c.warp
        before, w["t"] = w["t"], w["t"] + dt * min(self.wild, 1.6)
        if before < 0.5 <= w["t"]:                      # through the wormhole
            c.pos = w["dst"].copy()
            c.trail.clear()
            a = random.uniform(0, 2 * math.pi)
            c.vel = CRUISE * 1.8 * np.array([math.cos(a), math.sin(a)])
            self.ring(c.pos, c.size * 3, c.hue + 0.3, 1.0)
            self.sparks.emit(90, c.pos, c.vel * 0.5, 700, c.hue + 0.3, 0.15, 1.0, 16)
            if self.mixing:
                c.style = random.choice([s for s in STYLES if s != c.style])
        t = w["t"]
        if t < 0.5:
            c.scale = 1 - smooth(0.08, 0.5, t)
        else:                                           # pop out, overshooting a little
            u = min(1.0, (t - 0.5) / 0.4) - 1
            c.scale = 1 + 2.7 * u ** 3 + 1.7 * u ** 2
        if t >= WARP_TIME:
            c.warp, c.scale, c.plan = None, 1.0, ("bounce", None, self.time + random.uniform(1, 3) / self.wild)
            if c.blinks > 0:
                c.blinks -= 1
                self.teleport(c)

    def portals(self):
        """(position, radius, openness, hue) of every open portal."""
        out = []
        for c in self.cubes:
            if c.warp:
                t = c.warp["t"]
                out.append((c.warp["src"], c.size * 1.25, smooth(0, 0.14, t) * (1 - smooth(0.48, 0.66, t)), c.hue))
                out.append((c.warp["dst"], c.size * 1.25, smooth(0.3, 0.48, t) * (1 - smooth(0.85, WARP_TIME, t)),
                            c.hue + 0.3))
        return [p for p in out if p[2] > 0.05]

    def mouse_play(self, dt):
        """Reactions to the bare cursor. None of these take the mouse from other apps."""
        if self.magnet and random.random() < 40 * dt:
            self.sparks.emit(3, self.cursor, (0, 0), 260, self.time * 0.3, 0.2, 0.7, 12, 0)
        speed = float(np.linalg.norm(self.cursor_speed))
        for c in self.cubes:
            if not self.playful or c.grabbed or c.warp or self.magnet:
                c.hovered = 0.0
                continue
            # Did the cursor's last sweep pass through the cube?
            back = -self.cursor_speed * dt
            t = np.clip((c.pos - self.cursor) @ back / max(float(back @ back), 1e-6), 0, 1)
            touching = np.linalg.norm(self.cursor + back * t - c.pos) < c.size * 0.6
            if touching and speed > 1500 and self.time - c.last_swat > 0.5:     # swatted!
                c.last_swat, c.aiming = self.time, None
                c.plan = ("bounce", None, self.time + 2.5)
                c.vel = self.cursor_speed / speed * min(speed * 0.8, 3000)
                c.spin = np.array([c.vel[1], c.vel[0], 0]) / c.half * 0.5
                c.flash = 1.0
                self.ring(c.pos, c.size * 2.6, c.hue)
                self.sparks.emit(60, self.cursor, c.vel * 0.3, 500, c.hue, 0.15, 0.9, 15)
            # Resting the cursor on a cube means it is in the way, so it leaves.
            c.hovered = c.hovered + dt if touching and speed < 60 else 0.0
            if c.hovered > 0.7 and self.behavior != "follow":
                self.teleport(c)

    def click(self):
        """A click near a cube startles it (the click still goes to the app underneath)."""
        near = [c for c in self.cubes if self.playful and not c.grabbed and not c.warp
                and np.linalg.norm(c.pos - self.cursor) < c.size * 2.2]
        for c in near:
            d = c.pos - self.cursor
            c.vel = c.vel * 0.3 + d / max(float(np.linalg.norm(d)), 1.0) * 1300
            c.spin = np.random.uniform(-9, 9, 3)
            c.flash, c.plan, c.aiming = 0.8, ("bounce", None, self.time + 1.5), None
        if near:
            self.ring(self.cursor, near[0].size * 2.4, near[0].hue, 0.9)

    def next_plan(self, c):
        """Choose what a roaming cube does next."""
        kinds = ["glide", "dash", "orbit", "bounce", "warp", "visit", "slam", "blink", "split"]
        weights = [30, 22, 14, 14, 12, 8, 0, 0, 0]
        if self.wild > 1:
            weights = [14, 28, 10, 8, 14, 7, 12, 8, 9]
        if c.dies:                      # the little ones just zoom about
            weights = [20, 40, 20, 20, 0, 0, 0, 0, 0]
        if not self.playful:
            weights[5] = 0
        kind = random.choices(kinds, weights)[0]
        where = self.other_screen(c.pos) if random.random() < 0.6 else self.screen_at(c.pos)
        spot, until = where.spot(c.size), self.time + random.uniform(3, 5) / math.sqrt(self.wild)
        if kind in ("warp", "blink"):
            c.blinks = random.randint(2, 4) if kind == "blink" else 0
            self.teleport(c)
        elif kind == "split":
            self.split(c)
        elif kind == "slam":
            here = self.screen_at(c.pos)
            spot, until = np.array([c.pos[0], here.lo[1] + c.size]), self.time + 2.5
        elif kind == "dash":
            d = spot - c.pos
            c.squash_dir = d / max(float(np.linalg.norm(d)), 1.0) * (1, -1)
            c.squash_vel += 5
            self.ring(c.pos, c.size * 2, c.hue, 0.8)
        elif kind == "orbit":
            spot = c.pos + np.random.uniform(-1, 1, 2) * c.size * 2
        elif kind == "visit":
            until += 2
        c.plan = (kind, spot, until)

    def roam(self, c, dt):
        kind, spot, until = c.plan
        if self.time > until or (kind in ("glide", "dash") and np.linalg.norm(spot - c.pos) < c.size):
            if self.behavior == "roam":
                self.next_plan(c)
            else:
                c.plan = ("bounce", None, self.time)
            kind, spot, until = c.plan
        if kind == "visit":
            spot = self.cursor
        if kind == "slam":              # climb, hang for a beat, then come down hard
            if spot is not None and c.pos[1] > spot[1] + 30:
                c.vel += (np.array([0, -1500.0]) - c.vel) * min(1, 6 * dt)
            else:
                c.plan = (kind, None, until)
                c.vel[0] *= math.exp(-6 * dt)
                c.vel[1] = max(c.vel[1], -120) + 9000 * dt
        elif kind in ("glide", "dash"):
            d = spot - c.pos
            speed, grip = (520, 1.6) if kind == "glide" else (2300, 5.0)
            speed *= math.sqrt(self.wild) if kind == "dash" else self.wild
            sway = np.array([-d[1], d[0]]) * 0.35 * math.sin(self.time * 2.1 + c.hue * 6) * (kind == "glide")
            d = d + sway
            c.vel += (d / max(float(np.linalg.norm(d)), 1.0) * speed - c.vel) * min(1, grip * dt)
        elif kind in ("orbit", "visit"):
            self.circle(c, spot, c.size * 1.9, 620 * self.wild, dt)
        else:
            self.cruise(c, dt)

    @staticmethod
    def circle(c, centre, radius, speed, dt):
        d = c.pos - centre
        dist = max(float(np.linalg.norm(d)), 1.0)
        n = d / dist
        inward = max(-1.0, min(1.0, (dist - radius) / radius))
        want = np.array([-n[1], n[0]]) * speed * (1 - 0.6 * abs(inward)) - n * inward * speed * 1.6
        c.vel += (want - c.vel) * min(1, 6 * dt)

    def cruise(self, c, dt):
        speed = max(float(np.linalg.norm(c.vel)), 1.0)
        c.vel *= 1 + (CRUISE * self.wild / speed - 1) * min(1, 0.7 * dt)

    def move(self, c, dt):
        to_cursor = self.cursor - c.pos
        dist = max(float(np.linalg.norm(to_cursor)), 1.0)
        if c.grabbed:
            c.vel += (to_cursor * 260 - c.vel * 26) * dt
        elif c.aiming and self.time > c.aim_until:      # another cube is in the way
            c.aiming = None
        elif c.aiming:
            corner, way = c.aiming
            goal = corner - way * (np.abs(c.outline()).max(0) + 10)     # just clear of both walls
            d = goal - c.pos
            c.vel = d / max(float(np.linalg.norm(d)), 1.0) * 1400
            if np.abs(d).max() < 15:                                    # then hit them together
                c.pos, c.vel, c.aiming = goal + way * 14, way * 640, None
        elif c.warp:
            c.vel *= math.exp(-(9 if c.warp["t"] < 0.5 else 0) * dt)
            c.spin += c.spin * (6 if c.warp["t"] < 0.5 else 0) * dt
        elif self.magnet:
            i = self.cubes.index(c)
            self.circle(c, self.cursor, c.size * (1.3 + 0.75 * i), 1500, dt)
        elif self.vortex and self.time < self.vortex[1]:
            i = self.cubes.index(c)
            self.circle(c, self.vortex[0], c.size * (1.4 + 0.55 * i), 1100 * self.wild, dt)
        elif self.behavior == "roam" or c.plan[0] == "slam":
            self.roam(c, dt)
        elif self.behavior == "gravity":
            c.vel[1] += 2300 * dt
            if c.rested > 1.1:
                c.rested = 0.0
                c.vel = np.array([random.uniform(-650, 650), -random.uniform(900, 1900)])
                c.spin = np.random.uniform(-4, 4, 3)
        elif self.behavior == "follow":
            pull = to_cursor / dist * max(dist - c.size * 1.3, 0)
            c.vel += (pull * 14 - c.vel * 3.2) * dt
        else:
            self.cruise(c, dt)
            if self.behavior == "shy" and dist < c.size * 0.9:
                self.teleport(c)                                        # cornered: vanish
            elif self.behavior == "shy" and dist < c.size * 2.6:
                c.vel -= to_cursor / dist * 5200 * (1 - dist / (c.size * 2.6)) * dt
        speed = float(np.linalg.norm(c.vel))
        if speed > 4200:
            c.vel *= 4200 / speed
        c.pos += c.vel * dt

        rate = float(np.linalg.norm(c.spin))
        if rate > 1.6:
            c.spin *= 1 - min(1, 0.8 * dt) * (1 - 1.6 / rate)
        elif self.behavior != "gravity":
            c.spin *= 1 + 0.5 * dt
        q, r = np.linalg.qr(rotation(c.spin * dt) @ c.rot)   # stay orthonormal
        c.rot = q * np.sign(np.diag(r))
        c.squash_vel += (-520 * c.squash - 11 * c.squash_vel) * dt
        c.squash += c.squash_vel * dt
        self.walls(c, dt)

    def walls(self, c, dt):
        if c.warp and c.warp["t"] < 0.5:
            return
        pts = c.outline()
        lo, hi = pts.min(0), pts.max(0)
        start, end = self.bounds(c.pos, pts)
        for axis in (0, 1):
            if c.pos[axis] + lo[axis] < start[axis]:
                c.pos[axis], out = start[axis] - lo[axis], -1
            elif c.pos[axis] + hi[axis] > end[axis]:
                c.pos[axis], out = end[axis] - hi[axis], 1
            else:
                continue
            impact = c.vel[axis] * out
            if impact <= 0:         # touching but already leaving
                continue
            floor = self.behavior == "gravity" and axis == 1 and out == 1
            along = c.vel[1 - axis]
            roll = -along * out if axis == 1 else along * out
            if floor and impact < 130:
                c.vel[1] = 0
                c.vel[0] *= math.exp(-1.5 * dt)
                c.rested += dt
                c.spin += (np.array([0, 0, roll / c.half]) - c.spin) * min(1, 6 * dt)
                continue
            if impact < 40 or self.time - c.last_hit[axis] < 0.06:   # leaning, not bouncing
                c.vel[axis] *= -0.5
                continue
            c.vel[axis] *= -0.78 if self.behavior == "gravity" or c.grabbed else -1
            c.spin = -c.spin * 0.9 + np.random.uniform(-1, 1, 3)
            c.spin[2] = 0.5 * c.spin[2] + 0.8 * roll / c.half
            self.impact(c, axis, out, impact, pts)

    def impact(self, c, axis, out, speed, pts):
        power = min(1.0, speed / 1100)
        c.squash_dir = np.eye(2)[axis]
        c.squash_vel += 2.2 + 5 * power
        c.flash = max(c.flash, 0.25 + 0.6 * power)
        c.bounces += 1
        at = c.pos + pts[np.argmax(pts[:, axis] * out)]
        away = np.zeros(2)
        away[axis] = -out * (120 + speed * 0.35)
        if speed > 90:
            self.ring(at, c.size * (1.2 + 2.2 * power), c.hue, 0.5 + 0.5 * power)
            self.sparks.emit(int(14 + 70 * power), at, away, 200 + speed * 0.4, c.hue, 0.1, 0.9, 14)
        if c.plan[0] == "slam" and axis == 1 and out == 1:
            self.slam_down(c, at)
        elif self.wild > 1 and power > 0.75 and random.random() < 0.4:
            here = self.screen_at(c.pos)
            self.bolt(at, np.clip(at + np.random.uniform(-450, 450, 2), here.lo, here.hi), c.hue)
        c.last_hit[axis] = self.time
        if abs(c.last_hit[0] - c.last_hit[1]) < CORNER_WINDOW and self.time - c.last_corner > 1:
            self.celebrate(c, min((k[0] for k in self.corners_at), default=at,
                                  key=lambda k: float(np.linalg.norm(k - c.pos))))
        elif self.mixing and c.bounces % SHUFFLE_EVERY == 0:
            self.restyle(c, random.choice([s for s in STYLES if s != c.style]))

    def collide(self):
        for a, b in itertools.combinations([c for c in self.cubes if not c.warp], 2):
            d = b.pos - a.pos
            dist, reach = max(float(np.linalg.norm(d)), 0.01), (a.size + b.size) * 0.66
            if dist >= reach:
                continue
            n = d / dist
            a.pos -= n * (reach - dist) / 2
            b.pos += n * (reach - dist) / 2
            hit = float((a.vel - b.vel) @ n)
            if hit <= 0:
                continue
            a.vel -= n * hit
            b.vel += n * hit
            a.spin, b.spin = b.spin + np.random.uniform(-1, 1, 3), a.spin + np.random.uniform(-1, 1, 3)
            for c in (a, b):
                c.squash_dir = n
                c.squash_vel += 2 + 4 * min(1, hit / 1100)
                c.flash = max(c.flash, 0.6)
            if hit > 90:
                self.ring((a.pos + b.pos) / 2, reach * 1.6, (a.hue + b.hue) / 2, 0.8)
                self.sparks.emit(50, (a.pos + b.pos) / 2, (0, 0), 520, (a.hue + b.hue) / 2, 0.3, 0.9, 15)

    # -- throwing --------------------------------------------------------
    def set_cursor(self, xy, now=None):
        if np.abs(self.cursor - xy).max() > 2:
            self.moved_at = self.time
        self.cursor = np.array(xy, dtype=float)
        self.cursor_trail.append((time.perf_counter() if now is None else now, self.cursor))
        (t0, p0), (t1, p1) = self.cursor_trail[max(0, len(self.cursor_trail) - 3)], self.cursor_trail[-1]
        self.cursor_speed = (p1 - p0) / (t1 - t0) if t1 > t0 else np.zeros(2)

    def cube_at_cursor(self):
        for c in reversed(self.cubes):
            if c.warp is None and np.linalg.norm(self.cursor - c.pos) < c.size * 0.8:
                return c
        return None

    def release(self):
        for c in self.cubes:
            if c.grabbed:
                c.grabbed = False
                (t0, p0), (t1, p1) = self.cursor_trail[0], self.cursor_trail[-1]
                if t1 > t0:
                    c.vel = (p1 - p0) / (t1 - t0)
                c.spin = np.array([c.vel[1], c.vel[0], 0]) / c.half * 0.5


class DesktopEyes(threading.Thread):
    """Grabs the small patches of desktop behind each cube, off the UI thread.

    Pixels only ever go to the GPU; nothing is stored or sent anywhere.
    """

    def __init__(self):
        super().__init__(daemon=True)
        self.wanted = []            # [(slot, centre, side)], replaced whole by the UI thread
        self.frames = {}            # slot -> (sequence, rect, bgra bytes)
        self.running = True

    def run(self):
        seq, complained = 0, False
        while self.running:
            try:
                with mss.mss() as sct:
                    whole = sct.monitors[0]
                    x0, y0 = whole["left"], whole["top"]
                    while self.running:
                        began = time.perf_counter()
                        for slot, centre, side in self.wanted:
                            side = min(int(side), whole["width"], whole["height"])
                            x = int(max(x0, min(x0 + whole["width"] - side, centre[0] - side / 2)))
                            y = int(max(y0, min(y0 + whole["height"] - side, centre[1] - side / 2)))
                            shot = sct.grab({"left": x, "top": y, "width": side, "height": side})
                            seq += 1
                            self.frames[slot] = (seq, (x, y, side, side), bytes(shot.raw))
                        time.sleep(max(0.004, 1 / 40 - (time.perf_counter() - began)))
            except Exception as e:  # locked screen, monitor unplugged, ...
                if not complained:
                    print(f"Desktop capture paused, will keep retrying: {e}", file=sys.stderr)
                complained, self.frames = True, {}
                time.sleep(2)


class Program:
    def __init__(self, vs, fs):
        self.id = GL.glCreateProgram()
        for kind, src in ((GL.GL_VERTEX_SHADER, vs), (GL.GL_FRAGMENT_SHADER, fs)):
            s = GL.glCreateShader(kind)
            GL.glShaderSource(s, src)
            GL.glCompileShader(s)
            if not GL.glGetShaderiv(s, GL.GL_COMPILE_STATUS):
                raise RuntimeError(GL.glGetShaderInfoLog(s).decode(errors="replace"))
            GL.glAttachShader(self.id, s)
        GL.glLinkProgram(self.id)
        if not GL.glGetProgramiv(self.id, GL.GL_LINK_STATUS):
            raise RuntimeError(GL.glGetProgramInfoLog(self.id).decode(errors="replace"))
        self.where = {}

    def use(self, **uniforms):
        GL.glUseProgram(self.id)
        self.set(**uniforms)

    def set(self, **uniforms):
        for name, v in uniforms.items():
            loc = self.where.get(name)
            if loc is None:
                loc = self.where[name] = GL.glGetUniformLocation(self.id, name)
            if isinstance(v, int):
                GL.glUniform1i(loc, v)
            elif isinstance(v, float):
                GL.glUniform1f(loc, v)
            else:
                v = np.ascontiguousarray(v, dtype=np.float32)
                if v.shape == (3, 3):
                    GL.glUniformMatrix3fv(loc, 1, GL.GL_TRUE, v)
                elif v.shape == (2, 2):
                    GL.glUniformMatrix2fv(loc, 1, GL.GL_TRUE, v)
                elif v.shape == (12,):
                    GL.glUniform1fv(loc, 12, v)
                elif v.shape == (12, 4):
                    GL.glUniform4fv(loc, 12, v)
                else:
                    (GL.glUniform2fv, GL.glUniform3fv, GL.glUniform4fv)[v.size - 2](loc, 1, v)

    def set_many(self, **arrays):
        """Uniform arrays of vec3 or mat3."""
        for name, v in arrays.items():
            v = np.ascontiguousarray(v, dtype=np.float32)
            loc = self.where.setdefault(name, None)
            if loc is None:
                loc = self.where[name] = GL.glGetUniformLocation(self.id, name)
            if v.ndim == 3:
                GL.glUniformMatrix3fv(loc, len(v), GL.GL_TRUE, v)
            else:
                GL.glUniform3fv(loc, len(v), v)


class Renderer:
    def __init__(self):
        self.cube = Program(shaders.CUBE_VS, shaders.CUBE_FS)
        self.halo = Program(shaders.QUAD_VS, shaders.HALO_FS)
        self.ring = Program(shaders.RING_VS, shaders.RING_FS)
        self.portal = Program(shaders.QUAD_VS, shaders.PORTAL_FS)
        self.bolt = Program(shaders.BOLT_VS, shaders.BOLT_FS)
        self.spark = Program(shaders.SPARK_VS, shaders.SPARK_FS)
        self.cube_vao, _ = self.buffer(cube_mesh(), (3, 3))
        self.quad_vao, _ = self.buffer(np.array([(-1, -1), (1, -1), (-1, 1), (1, 1)], np.float32), (2,))
        self.ring_vao, _ = self.buffer(np.array([(2 * math.pi * i / 72, side) for i in range(73) for side in (0, 1)],
                                                np.float32), (2,))
        self.spark_vao, self.spark_vbo = self.buffer(np.zeros((MAX_SPARKS, 7), np.float32), (4, 3))
        self.textures = {}          # slot -> [texture, sequence, rect]

    @staticmethod
    def buffer(data, layout):
        vao, vbo = GL.glGenVertexArrays(1), GL.glGenBuffers(1)
        GL.glBindVertexArray(vao)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, vbo)
        GL.glBufferData(GL.GL_ARRAY_BUFFER, data.nbytes, data, GL.GL_DYNAMIC_DRAW)
        offset = 0
        for i, n in enumerate(layout):
            GL.glEnableVertexAttribArray(i)
            GL.glVertexAttribPointer(i, n, GL.GL_FLOAT, False, data.shape[1] * 4, ctypes.c_void_p(offset))
            offset += n * 4
        GL.glBindVertexArray(0)
        return vao, vbo

    def backdrop(self, slot, frame):
        """Upload the newest desktop patch for a cube; returns its rect or None."""
        if frame is None:
            return None
        entry = self.textures.get(slot)
        if entry is None:
            entry = self.textures[slot] = [GL.glGenTextures(1), -1, None]
            GL.glBindTexture(GL.GL_TEXTURE_2D, entry[0])
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)
        GL.glBindTexture(GL.GL_TEXTURE_2D, entry[0])
        seq, rect, pixels = frame
        if seq != entry[1]:
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, rect[2], rect[3], 0,
                            GL.GL_BGRA, GL.GL_UNSIGNED_BYTE, pixels)
            GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
            entry[1], entry[2] = seq, rect
        return entry[2]

    def draw(self, world, frames, view):
        """Draw the part of the world that `view` (a Screen) looks at."""
        GL.glClearColor(0, 0, 0, 0)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_BLEND)
        GL.glEnable(GL.GL_PROGRAM_POINT_SIZE)
        GL.glBlendFunc(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        origin, screen = view.lo, view.hi - view.lo

        GL.glBindVertexArray(self.ring_vao)
        for pos, age, _, radius, hue, power in world.rings:
            front = 0.92 * radius * (1 - (1 - age) ** 3)
            width = min(26.0, radius * (0.012 + 0.05 * (1 - age)))
            self.ring.use(uScreen=screen, uCenter=pos - origin, uRadius=float(radius), uAge=float(age),
                          uHue=float(hue), uPower=float(power), uFront=float(front), uWidth=float(width),
                          uInner=float(max(0, front - 3 * width) if age > 0.35 else 0),
                          uOuter=float(min(radius, max(front + 3 * width, 130 if age < 0.35 else 0)) * 1.002))
            GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 146)
        GL.glBindVertexArray(self.quad_vao)
        for pos, radius, opened, hue in world.portals():
            self.portal.use(uScreen=screen, uCenter=pos - origin, uRadius=float(radius), uOpen=float(opened),
                            uHue=float(hue), uTime=world.time)
            GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        for a, b, age, _, hue, seed in world.bolts:
            mid = (a + b) / 2
            self.bolt.use(uScreen=screen, uCenter=mid - origin,
                          uA=a - mid, uB=b - mid, uAge=float(age), uHue=float(hue), uSeed=float(seed), uTime=world.time)
            GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        for slot, c in enumerate(world.cubes):
            if c.scale > 0.03 and view.distance(c.pos) < c.size * 3:
                self.draw_cube(slot, c, world.time, origin, screen, frames)

        points = world.sparks.vertices()
        points[:, :2] -= origin
        if len(points):
            self.spark.use(uScreen=screen)
            GL.glBindVertexArray(self.spark_vao)
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self.spark_vbo)
            GL.glBufferSubData(GL.GL_ARRAY_BUFFER, 0, points.nbytes, points)
            GL.glDrawArrays(GL.GL_POINTS, 0, len(points))
        GL.glBindVertexArray(0)
        GL.glDisable(GL.GL_CULL_FACE)
        GL.glUseProgram(0)

    def draw_cube(self, slot, c, now, origin, screen, frames):
        centre = c.pos - origin
        whole = c.boom is None
        pts = c.outline()
        # An edge glows brightly if either face touching it points at the viewer.
        centres = NORMALS @ c.rot.T * c.half
        facing = np.einsum("ij,ij->i", NORMALS @ c.rot.T, np.array([0, 0, c.focal]) - centres) > 0
        hidden = 0.3 if c.style in SEE_THROUGH else 0.0
        vis = np.array([1.0 if facing[f].any() else hidden for f in EDGE_FACES])
        seg = np.array([(*pts[a], *pts[b]) for a, b in EDGES])
        halo = dict(uScreen=screen, uCenter=centre, uRadius=c.half * 4, uHalf=c.half, uHue=c.hue,
                    uTime=now, uSeg=seg, uVis=vis, uAmount=float(1 + 1.2 * c.flash))
        GL.glDisable(GL.GL_CULL_FACE)
        GL.glBindVertexArray(self.quad_vao)
        speed = float(np.linalg.norm(c.vel))
        if speed > 750 and whole and not c.warp:            # ghosts of where it just was
            for i, back in enumerate((12, 8, 4)):
                if len(c.trail) > back:
                    at, old = c.trail[-1 - back]
                    self.halo.use(**{**halo, "uPass": 1, "uRadius": float(np.linalg.norm(old, axis=1).max() + 40), "uCenter": at - origin, "uVis": np.ones(12),
                                     "uHue": c.hue + 0.09 * (3 - i),
                                     "uSeg": np.array([(*old[a], *old[b]) for a, b in EDGES]),
                                     "uAmount": min(1.0, (speed - 750) / 900) * (0.18 + 0.16 * i)})
                    GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        self.halo.use(uPass=0, **halo)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)

        rect = self.backdrop(slot, frames.get(slot)) if c.style in USES_DESKTOP else None
        if rect:
            rect = (rect[0] - origin[0], rect[1] - origin[1], rect[2], rect[3])
        GL.glBindVertexArray(self.cube_vao)
        GL.glEnable(GL.GL_CULL_FACE)
        self.cube.use(uScreen=screen, uCenter=centre, uHalf=c.half, uFocal=c.focal, uTime=now, uHue=c.hue,
                      uSquash=c.squash_matrix(), uStyle=STYLES.index(c.style), uFlash=float(c.flash * 0.45),
                      uTex=0, uHasTex=1.0 if rect else 0.0, uRect=np.array(rect or (0, 0, 1, 1)))
        offsets, rots, cells, scales = zip(*c.cells())
        self.cube.set(uScale=float(scales[0]))
        self.cube.set_many(uOffsets=offsets, uRots=rots, uCells=cells)
        for cull in (GL.GL_FRONT, GL.GL_BACK) if c.style in SEE_THROUGH else (GL.GL_BACK,):
            GL.glCullFace(cull)
            GL.glDrawArraysInstanced(GL.GL_TRIANGLES, 0, 36, len(offsets))
        if whole:
            GL.glDisable(GL.GL_CULL_FACE)
            GL.glBindVertexArray(self.quad_vao)
            self.halo.use(**{**halo, "uPass": 1, "uRadius": float(np.linalg.norm(pts, axis=1).max() + 40)})
            GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)


class Win32:
    """The handful of Windows calls Qt has no API for."""
    EXSTYLE, TRANSPARENT, LAYERED = -20, 0x20, 0x80000
    LEFT_BUTTON, SHIFT, CTRL = 0x01, 0x10, 0x11
    EXCLUDE_FROM_CAPTURE, WM_HOTKEY, CTRL_ALT, NOREPEAT = 0x11, 0x0312, 0x3, 0x4000

    def __init__(self, hwnd):
        from ctypes import wintypes as wt
        self.wt, self.hwnd = wt, wt.HWND(hwnd)
        self.u = u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetWindowLongPtrW.argtypes, u.GetWindowLongPtrW.restype = [wt.HWND, ctypes.c_int], ctypes.c_ssize_t
        u.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
        u.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
        u.GetAsyncKeyState.restype = ctypes.c_short

    def click_through(self, on):
        s = self.u.GetWindowLongPtrW(self.hwnd, self.EXSTYLE) | self.LAYERED
        s = s | self.TRANSPARENT if on else s & ~self.TRANSPARENT
        self.u.SetWindowLongPtrW(self.hwnd, self.EXSTYLE, s)

    def hide_from_capture(self):
        return bool(self.u.SetWindowDisplayAffinity(self.hwnd, self.EXCLUDE_FROM_CAPTURE))

    def down(self, key):
        return self.u.GetAsyncKeyState(key) < 0

    def drop_hotkeys(self):
        for ident in range(len(HOTKEYS)):
            self.u.UnregisterHotKey(self.hwnd, ident)

    def hotkey(self, ident, letter):
        return bool(self.u.RegisterHotKey(self.hwnd, ident, self.CTRL_ALT | self.NOREPEAT, ord(letter)))

    def hotkey_id(self, message):
        msg = self.wt.MSG.from_address(int(message))
        return msg.wParam if msg.message == self.WM_HOTKEY else None


class Overlay(QOpenGLWidget):
    """A see-through window over one screen, showing that part of the world."""

    def __init__(self, stage, monitor):
        super().__init__()
        self.stage, self.world = stage, stage.world
        self.setWindowTitle("Desktop Cube")
        f = QtCore.Qt.WindowType
        self.setWindowFlags(f.FramelessWindowHint | f.WindowStaysOnTopHint | f.Tool
                            | f.WindowTransparentForInput | f.WindowDoesNotAcceptFocus)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating)
        g = monitor.geometry()
        # One pixel short: Windows treats an exactly screen-sized GL window as
        # exclusive fullscreen and paints its transparent areas black.
        self.setGeometry(g.x(), g.y(), g.width(), g.height() - 1)
        self.view = screen_of(monitor)
        self.renderer, self.win = None, None
        self.was_busy = True

    def launch(self):
        self.show()
        if WINDOWS:
            self.win = Win32(int(self.winId()))
            self.win.click_through(True)

    def refresh(self):
        """Repaint only if something is on this screen, plus once more to wipe it."""
        w, v = self.world, self.view
        busy = (any(v.distance(c.pos) < c.size * 3 for c in w.cubes)
                or any(v.distance(r[0]) < r[3] for r in w.rings)
                or any(v.distance(p[0]) < p[1] for p in w.portals())
                or any(v.distance((b[0] + b[1]) / 2) < np.linalg.norm(b[1] - b[0]) + 110 for b in w.bolts)
                or bool((np.all((w.sparks.pos > v.lo - 20) & (w.sparks.pos < v.hi + 20), axis=1)
                         & (w.sparks.life > 0)).any()))
        if busy or self.was_busy:
            self.update()
        self.was_busy = busy

    def nativeEvent(self, kind, message):
        if self.win:
            ident = self.win.hotkey_id(message)
            if ident is not None and ident < len(HOTKEYS):
                HOTKEYS[ident][1](self.world)
                return True, 0
        return False, 0

    # -- OpenGL ----------------------------------------------------------
    def initializeGL(self):
        try:
            self.renderer = Renderer()
        except Exception:
            traceback.print_exc()
            print("Could not start OpenGL 3.3. Try updating your graphics driver.", file=sys.stderr)
            QtCore.QTimer.singleShot(0, lambda: QtWidgets.QApplication.exit(1))

    def paintGL(self):
        if self.renderer:
            self.renderer.draw(self.world, self.stage.eyes.frames if self.stage.eyes else {}, self.view)

    # -- mouse (only while Ctrl is held over a cube) ----------------------
    def mousePressEvent(self, e):
        c = self.world.cube_at_cursor()
        if c is None:
            return
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            c.grabbed, c.aiming, c.rested = True, None, 0.0
            self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
        elif e.button() == QtCore.Qt.MouseButton.MiddleButton:
            self.world.next_style()
        elif e.button() == QtCore.Qt.MouseButton.RightButton and self.stage.menu:
            self.stage.menu.popup(QtGui.QCursor.pos())

    def mouseReleaseEvent(self, e):
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            self.world.release()

    def mouseDoubleClickEvent(self, e):
        c = self.world.cube_at_cursor()
        if c and e.button() == QtCore.Qt.MouseButton.LeftButton:
            self.world.explode(c)

    def wheelEvent(self, e):
        self.world.set_size(self.world.size * 1.1 ** (e.angleDelta().y() / 120))


def screen_of(monitor):
    g, dpr = monitor.geometry(), monitor.devicePixelRatio()
    return Screen(g.x(), g.y(), round(g.width() * dpr), round((g.height() - 1) * dpr))


class Stage(QtCore.QObject):
    """Runs the world and keeps one overlay window on every screen."""

    def __init__(self, args):
        super().__init__()
        self.args, self.menu, self.eyes = args, None, None
        self.dpr = QtGui.QGuiApplication.primaryScreen().devicePixelRatio()
        self.world = World([screen_of(m) for m in self.monitors()], (args.size or 170) * self.dpr,
                           args.count or 1, args.style or "glass", args.behavior or "roam", args.style is None,
                           args.wildness or "wild")
        self.world.dpr = self.dpr
        self.world.auto = True
        self.world.pins = {k for k in ("style", "behavior", "wildness", "count", "size") if getattr(args, k)}
        self.views = []
        self.interactive, self.clicking, self.magnet_since = False, False, None
        self.last, self.pace = time.perf_counter(), 1 / 60
        self.timer = QtCore.QTimer(self)
        self.timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        # Rebuild when monitors are plugged in, removed or rearranged.
        self.settle = QtCore.QTimer(self)
        self.settle.setSingleShot(True)
        self.settle.setInterval(700)
        self.settle.timeout.connect(self.rebuild)
        app = QtGui.QGuiApplication.instance()
        app.screenAdded.connect(self.watch)
        app.screenRemoved.connect(lambda _: self.settle.start())
        for m in app.screens():
            m.geometryChanged.connect(lambda _: self.settle.start())

    def watch(self, monitor):
        monitor.geometryChanged.connect(lambda _: self.settle.start())
        self.settle.start()

    def monitors(self):
        primary = QtGui.QGuiApplication.primaryScreen()
        return [primary] if self.args.primary_only else QtGui.QGuiApplication.screens()

    def launch(self):
        self.rebuild()
        fastest = max(m.refreshRate() for m in self.monitors())
        self.timer.start(max(4, int(1000 / max(fastest, 30))))

    def rebuild(self):
        monitors = self.monitors()
        if not monitors:
            return
        for v in self.views:
            if v.win:
                v.win.drop_hotkeys()
            v.close()
            v.deleteLater()
        self.world.set_screens([screen_of(m) for m in monitors])
        self.views = [Overlay(self, m) for m in monitors]
        self.interactive = False
        for v in self.views:
            v.launch()
        if WINDOWS:
            # The cube must not see itself in its own reflections.
            if self.args.capturable:
                print("Visible to screen recorders, so glass/disco/negative use plain colours.")
            elif not all([v.win.hide_from_capture() for v in self.views]):
                print("Needs Windows 10 2004+ to see the desktop; using plain colours.", file=sys.stderr)
            else:
                if self.eyes:
                    self.eyes.running = False       # start afresh with the new layout
                self.eyes = DesktopEyes()
                self.eyes.start()
            for ident, (key, _) in enumerate(HOTKEYS):
                if not self.views[0].win.hotkey(ident, key):
                    print(f"Ctrl+Alt+{key} is taken by another app; use the tray menu.", file=sys.stderr)
        self.last = time.perf_counter()

    def cursor(self):
        """The cursor in physical desktop pixels."""
        p = QtGui.QCursor.pos()
        m = QtGui.QGuiApplication.screenAt(p) or QtGui.QGuiApplication.primaryScreen()
        g, dpr = m.geometry(), m.devicePixelRatio()
        return g.x() + (p.x() - g.x()) * dpr, g.y() + (p.y() - g.y()) * dpr

    def read_mouse(self, now):
        world, win = self.world, self.views[0].win
        ctrl, clicking = win.down(win.CTRL), win.down(win.LEFT_BUTTON)
        if clicking and not self.clicking and not self.interactive:
            world.click()
        self.clicking = clicking
        # Ctrl+Shift must be held a moment, so ordinary shortcuts do not set it off.
        held = world.playful and ctrl and win.down(win.SHIFT)
        self.magnet_since = (self.magnet_since or now) if held else None
        world.magnet = held and now - self.magnet_since > 0.35
        # Clicks pass straight through unless Ctrl is held over a cube.
        want = any(c.grabbed for c in world.cubes) or (ctrl and not held and world.cube_at_cursor() is not None)
        if want != self.interactive:
            self.interactive = want
            for v in self.views:
                v.win.click_through(not want)
                v.setCursor(QtCore.Qt.CursorShape.OpenHandCursor if want else QtCore.Qt.CursorShape.ArrowCursor)

    def tick(self):
        now = time.perf_counter()
        dt, self.last = now - self.last, now
        world = self.world
        self.pace += (min(dt, 0.1) - self.pace) * 0.02      # smoothed frame time
        world.struggling = self.pace > (1 / 50 if world.struggling else 1 / 40)
        world.set_cursor(self.cursor())
        if WINDOWS:
            self.read_mouse(now)
        world.step(dt)
        if self.eyes:
            self.eyes.wanted = [(i, c.warp["dst"] if c.warp and c.warp["t"] > 0.4 else c.pos + c.vel * 0.03,
                                 c.size * 3.2) for i, c in enumerate(world.cubes) if c.style in USES_DESKTOP]
        for v in self.views:
            v.refresh()

    def stop(self):
        self.timer.stop()
        if self.eyes:
            self.eyes.running = False
            self.eyes.join(1)


HOTKEYS = [
    ("Q", lambda world: QtWidgets.QApplication.quit()),
    ("S", lambda world: world.next_style()),
    ("B", lambda world: world.explode()),
    ("X", lambda world: world.aim()),
    ("T", lambda world: world.teleport()),
    ("M", lambda world: world.split()),
]


def cube_icon():
    pm = QtGui.QPixmap(64, 64)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setPen(QtGui.QPen(QtGui.QColor("white"), 2))
    for color, pts in (("#22d3ee", [(32, 4), (58, 18), (32, 32), (6, 18)]),
                       ("#8b5cf6", [(6, 18), (32, 32), (32, 61), (6, 46)]),
                       ("#ec4899", [(58, 18), (32, 32), (32, 61), (58, 46)])):
        p.setBrush(QtGui.QColor(color))
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(*q) for q in pts]))
    p.end()
    return QtGui.QIcon(pm)


def build_menu(stage):
    world, menu = stage.world, QtWidgets.QMenu()
    score = menu.addAction("")
    score.setEnabled(False)
    menu.addSeparator()
    keys = "\tCtrl+Alt+%s" if WINDOWS else "%.0s"

    def submenu(title, items, current, choose):
        sub, group, actions = menu.addMenu(title), QtGui.QActionGroup(menu), []
        for value, label in items:
            act = sub.addAction(label)
            act.setCheckable(True)
            group.addAction(act)
            act.triggered.connect(lambda _, v=value: choose(v))
            actions.append((act, value))
        menu.aboutToShow.connect(lambda: [a.setChecked(v == current()) for a, v in actions])

    def setting(what, title, items, current, scale=1):
        submenu(title, [("auto", "Automatic"), *items],
                lambda: current() if what in world.pins else "auto",
                lambda v: world.pin(what, v if scale == 1 or v == "auto" else v * scale))

    setting("style", "Style", [(s, s.capitalize()) for s in STYLES], lambda: world.style)
    setting("behavior", "Behavior", BEHAVIORS.items(), lambda: world.behavior)
    setting("wildness", "Wildness", [(k, k.capitalize()) for k in WILDNESS], lambda: world.wildness)
    setting("count", "Cubes", [(n, str(n)) for n in range(1, MAX_CUBES + 1)], lambda: world.count)
    setting("size", "Size", [(100, "Small"), (170, "Medium"), (260, "Large"), (400, "Huge")],
            lambda: round(world.size / stage.dpr), stage.dpr)
    menu.addSeparator()
    playful = menu.addAction("React to the mouse")
    playful.setCheckable(True)
    playful.setChecked(True)
    playful.toggled.connect(lambda on: setattr(world, "playful", on))
    menu.addSeparator()
    menu.addAction("Next style" + keys % "S", world.next_style)
    menu.addAction("Explode" + keys % "B", lambda: world.explode())
    menu.addAction("Split into a swarm" + keys % "M", lambda: world.split())
    menu.addAction("Teleport" + keys % "T", lambda: world.teleport())
    menu.addAction("Aim for the corner" + keys % "X", world.aim)
    menu.addSeparator()
    menu.addAction("Quit" + keys % "Q", QtWidgets.QApplication.quit)
    menu.aboutToShow.connect(lambda: score.setText(f"Corner hits: {world.corners}"))
    return menu


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="A ridiculous 3D cube that lives on your desktop. It runs itself: "
                                "anything you do not set below keeps changing.")
    p.add_argument("--style", choices=STYLES, help="keep one style")
    p.add_argument("--behavior", choices=list(BEHAVIORS))
    p.add_argument("--wildness", choices=list(WILDNESS))
    p.add_argument("--size", type=int, help=f"cube size in pixels, {MIN_SIZE}-{MAX_SIZE}")
    p.add_argument("--count", type=int, help=f"number of cubes, 1-{MAX_CUBES}")
    p.add_argument("--primary-only", action="store_true", help="stay on the main screen")
    p.add_argument("--capturable", action="store_true",
                   help="let screenshots and recorders see the cube (turns off desktop refraction)")
    args = p.parse_args(argv)
    if args.size is not None:
        args.size = max(MIN_SIZE, min(MAX_SIZE, args.size))
    if args.count is not None:
        args.count = max(1, min(MAX_CUBES, args.count))
    return args


def main():
    args = parse_args()
    signal.signal(signal.SIGINT, signal.SIG_DFL)    # let Ctrl+C in the terminal work
    fmt = QtGui.QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QtGui.QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setAlphaBufferSize(8)
    fmt.setSwapInterval(0)      # the timer sets the pace; waiting on each screen in turn would halve it
    QtGui.QSurfaceFormat.setDefaultFormat(fmt)
    app = QtWidgets.QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)

    stage = Stage(args)
    stage.menu = build_menu(stage)
    tray = QtWidgets.QSystemTrayIcon(cube_icon())
    tray.setToolTip("Desktop Cube")
    tray.setContextMenu(stage.menu)
    tray.activated.connect(lambda why: stage.world.explode()
                           if why == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger else None)
    tray.show()
    stage.launch()
    code = app.exec()
    stage.stop()
    tray.hide()
    sys.exit(code)


if __name__ == "__main__":
    main()

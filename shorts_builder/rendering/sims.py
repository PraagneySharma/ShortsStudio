"""Original, procedurally generated "satisfying" animations for split-screen Shorts.

Everything here is drawn from code (no images, sprites or sounds from any
game), so the bottom half of a split-screen Short is entirely our own work.

    ring_escape   a ball bouncing inside spinning rings, each with a gap; every
                  ring it escapes through bursts and the next one is harder
    marble_race   six coloured marbles race down a peg board; the first across
                  the line wins the round and the tally is kept on screen

`render_sim()` writes a silent MP4 and returns the times of the bounces, and
`write_pings()` turns those into a quiet WAV of bounce sounds.
"""
from __future__ import annotations

import colorsys
import math
import random
import subprocess
import wave
from pathlib import Path

from PIL import Image, ImageDraw

SIMS = ("ring_escape", "marble_race")
FPS = 30
SCALE = 2          # draw at 2x and shrink, for smooth edges
HUD_TOP = 95       # caption strip sits over the top of the animation in a split screen


def _font(size, italic=False):
    from .fast_render import _font as font
    return font(size, italic)


def _hue(h, s=0.85, v=1.0):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return int(r * 255), int(g * 255), int(b * 255)


def _background(w, h, top, bottom):
    """A vertical gradient (drawn once, copied every frame)."""
    image = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(image)
    for y in range(h):
        t = y / max(1, h - 1)
        draw.line([(0, y), (w, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    return image


def _hud(draw, text, w, y, size, fill=(255, 255, 255)):
    font = _font(size)
    width = font.getlength(text)
    draw.text(((w - width) / 2, y), text, font=font, fill=fill,
              stroke_width=max(2, size // 12), stroke_fill=(0, 0, 0))


# ------------------------------------------------------------------ ring escape
class RingEscape:
    """Ball inside concentric spinning rings. Bounces gain a little energy so it
    never settles; a ring's gap slowly widens while the ball is stuck so the
    escapes keep coming."""

    def __init__(self, w, h, seed=0):
        self.w, self.h = w, h
        self.rng = random.Random(seed)
        self.cx, self.cy = w / 2, h * 0.6
        self.ball_r = 22 * SCALE
        self.level = 0
        self.escaped_total = 0
        self.events = []        # (seconds, pitch 0..1)
        self.particles = []
        self.flash = 0.0
        self.bg = _background(w, h, (14, 10, 32), (4, 4, 12))
        self._new_level()

    def _new_level(self):
        self.level += 1
        count = min(8, 4 + self.level)
        inner, outer = 100 * SCALE, min(self.w, self.h) * 0.39
        step = (outer - inner) / max(1, count - 1)
        self.rings = []
        for k in range(count):
            direction = 1 if k % 2 == 0 else -1
            self.rings.append({
                "r": inner + k * step,
                "angle": self.rng.uniform(0, 2 * math.pi),
                "speed": direction * self.rng.uniform(0.7, 1.5),
                "gap": self.rng.uniform(0.42, 0.55),
                "hue": (self.level * 0.17 + k / count * 0.6) % 1.0,
            })
        self.total = count
        self.stuck = 0.0
        self.x, self.y = self.cx, self.cy
        a = self.rng.uniform(0, 2 * math.pi)
        speed = 520 * SCALE
        self.vx, self.vy = math.cos(a) * speed, math.sin(a) * speed

    def _burst(self, ring):
        for _ in range(70):
            a = self.rng.uniform(0, 2 * math.pi)
            # Pieces fly off the ring itself.
            px, py = self.cx + math.cos(a) * ring["r"], self.cy + math.sin(a) * ring["r"]
            speed = self.rng.uniform(80, 420) * SCALE
            self.particles.append([px, py, math.cos(a) * speed, math.sin(a) * speed,
                                   self.rng.uniform(0.5, 1.1), _hue(ring["hue"])])

    def step(self, t, dt):
        gravity = 900 * SCALE
        self.vy += gravity * dt
        self.x += self.vx * dt
        self.y += self.vy * dt
        self.stuck += dt
        for ring in self.rings:
            ring["angle"] = (ring["angle"] + ring["speed"] * dt) % (2 * math.pi)
        for p in self.particles:
            p[0] += p[2] * dt
            p[1] += p[3] * dt
            p[3] += gravity * 0.6 * dt
            p[4] -= dt
        self.particles = [p for p in self.particles if p[4] > 0]
        self.flash = max(0.0, self.flash - dt * 2.5)

        dx, dy = self.x - self.cx, self.y - self.cy
        dist = math.hypot(dx, dy) or 1e-6
        if self.rings:
            ring = self.rings[0]
            # Gaps open up a little while the ball is stuck, so it always gets out.
            gap = min(1.4, ring["gap"] * (1 + 0.1 * self.stuck))
            if dist + self.ball_r >= ring["r"]:
                theta = math.atan2(dy, dx)
                offset = (theta - ring["angle"] + math.pi) % (2 * math.pi) - math.pi
                margin = math.asin(min(1.0, self.ball_r / ring["r"]))
                if abs(offset) < gap / 2 - margin:
                    if dist - self.ball_r > ring["r"] + 6 * SCALE:
                        self.rings.pop(0)
                        self.escaped_total += 1
                        self.stuck = 0.0
                        self.flash = 1.0
                        self._burst(ring)
                        self.events.append((t, 1.0))
                        boost = 1.06
                        self.vx *= boost
                        self.vy *= boost
                elif dist - self.ball_r < ring["r"]:
                    nx, ny = dx / dist, dy / dist
                    dot = self.vx * nx + self.vy * ny
                    if dot > 0:
                        self.vx -= 2 * dot * nx
                        self.vy -= 2 * dot * ny
                        # The spinning wall drags the ball along a little.
                        spin = ring["speed"] * ring["r"] * 0.08
                        self.vx += -ny * spin
                        self.vy += nx * spin
                        speed = math.hypot(self.vx, self.vy)
                        target = min(1500 * SCALE, max(480 * SCALE, speed * 1.012))
                        self.vx *= target / speed
                        self.vy *= target / speed
                        self.events.append((t, 0.15 + 0.6 * (1 - len(self.rings) / self.total)))
                    self.x = self.cx + nx * (ring["r"] - self.ball_r)
                    self.y = self.cy + ny * (ring["r"] - self.ball_r)
        elif self.y > self.h + self.ball_r or dist > max(self.w, self.h):
            # Every ring escaped and the ball has left the screen: next level.
            self._new_level()

    def draw(self, image):
        draw = ImageDraw.Draw(image)
        if self.flash > 0:
            glow = int(60 * self.flash)
            draw.rectangle((0, 0, self.w, self.h), fill=(glow, glow, int(glow * 1.4)))
        for ring in self.rings:
            gap = min(1.4, ring["gap"] * (1 + 0.1 * self.stuck))
            start = math.degrees(ring["angle"] + gap / 2)
            end = math.degrees(ring["angle"] + 2 * math.pi - gap / 2)
            r = ring["r"]
            box = (self.cx - r, self.cy - r, self.cx + r, self.cy + r)
            draw.arc(box, start, end, fill=_hue(ring["hue"]), width=9 * SCALE)
        for x, y, _, _, life, color in self.particles:
            s = 5 * SCALE * min(1.0, life * 1.5)
            draw.ellipse((x - s, y - s, x + s, y + s), fill=color)
        for k, (tx, ty) in enumerate(self.trail):
            fade = (k + 1) / (len(self.trail) + 1)
            s = self.ball_r * fade * 0.8
            draw.ellipse((tx - s, ty - s, tx + s, ty + s),
                         fill=tuple(int(c * fade * 0.6) for c in (255, 255, 255)))
        r = self.ball_r
        color = _hue(0.12 * self.escaped_total + 0.1, 0.35)
        draw.ellipse((self.x - r, self.y - r, self.x + r, self.y + r), fill=color,
                     outline=(255, 255, 255), width=3 * SCALE)
        _hud(draw, f"LEVEL {self.level}", self.w, HUD_TOP * SCALE, 46 * SCALE, (255, 230, 0))
        left = len(self.rings)
        _hud(draw, f"{self.total - left}/{self.total} RINGS ESCAPED", self.w,
             (HUD_TOP + 58) * SCALE,
             34 * SCALE)

    def frames(self, seconds, fps=FPS, substeps=8):
        self.trail = []
        dt = 1.0 / fps / substeps
        for frame in range(int(round(seconds * fps))):
            for s in range(substeps):
                self.step(frame / fps + s * dt, dt)
            self.trail = (self.trail + [(self.x, self.y)])[-10:]
            image = self.bg.copy()
            self.draw(image)
            yield image


# ------------------------------------------------------------------ marble race
MARBLES = (("RED", (235, 64, 52)), ("BLUE", (52, 120, 235)), ("GREEN", (60, 200, 90)),
           ("YELLOW", (250, 210, 40)), ("PURPLE", (160, 80, 220)), ("ORANGE", (250, 140, 30)))


class MarbleRace:
    """Marbles drop through a staggered peg board; first past the line wins."""

    def __init__(self, w, h, seed=0):
        self.w, self.h = w, h
        self.rng = random.Random(seed)
        self.r = 21 * SCALE
        self.peg_r = 8 * SCALE
        self.left, self.right = 40 * SCALE, w - 40 * SCALE
        self.top = (HUD_TOP + 160) * SCALE
        self.finish = h - 70 * SCALE
        self.spacing = 84 * SCALE
        self.pegs, self.rows = [], {}
        row = 0
        y = self.top + 60 * SCALE
        while y < self.finish - 60 * SCALE:
            offset = self.spacing / 2 if row % 2 else 0
            x = self.left + self.spacing / 2 + offset
            while x < self.right - self.r:
                self.pegs.append((x, y))
                self.rows.setdefault(row, []).append((x, y))
                x += self.spacing
            y += self.spacing * 0.82
            row += 1
        self.row_y = [self.rows[k][0][1] for k in sorted(self.rows)]
        self.wins = {name: 0 for name, _ in MARBLES}
        self.round = 0
        self.events = []
        self.banner = None      # (text, color, seconds left)
        self.bg = _background(w, h, (18, 24, 40), (8, 10, 18))
        draw = ImageDraw.Draw(self.bg)
        for x, y in self.pegs:
            s = self.peg_r
            draw.ellipse((x - s, y - s, x + s, y + s), fill=(200, 205, 220))
        square = 14 * SCALE
        for k, x in enumerate(range(int(self.left), int(self.right), square)):
            for j in range(2):
                if (k + j) % 2 == 0:
                    draw.rectangle((x, self.finish + j * square, x + square,
                                    self.finish + (j + 1) * square), fill=(240, 240, 240))
        draw.rectangle((0, 0, self.left, h), fill=(30, 36, 56))
        draw.rectangle((self.right, 0, w, h), fill=(30, 36, 56))
        self._new_round()

    def _new_round(self):
        self.round += 1
        order = list(MARBLES)
        self.rng.shuffle(order)
        span = (self.right - self.left - 2 * self.r) / len(order)
        self.marbles = []
        for k, (name, color) in enumerate(order):
            x = self.left + self.r + span * (k + 0.5) + self.rng.uniform(-10, 10) * SCALE
            self.marbles.append({"name": name, "color": color, "x": x,
                                 "y": self.top - self.rng.uniform(0, 40) * SCALE,
                                 "vx": self.rng.uniform(-60, 60) * SCALE, "vy": 0.0,
                                 "done": False})
        self.winner = None
        self.wait = 0.0
        self.last_ping = -1.0

    def _ping(self, t, pitch):
        if t - self.last_ping > 0.07:
            self.events.append((t, pitch))
            self.last_ping = t

    def _near_pegs(self, y):
        for k, py in enumerate(self.row_y):
            if abs(py - y) < self.spacing:
                yield from self.rows[k]

    def step(self, t, dt):
        gravity = 1100 * SCALE
        if self.banner:
            text, color, left = self.banner
            self.banner = (text, color, left - dt) if left - dt > 0 else None
        if self.winner:
            self.wait -= dt
            if self.wait <= 0:
                self._new_round()
            return
        reach = self.r + self.peg_r
        for m in self.marbles:
            if m["done"]:
                continue
            m["vy"] += gravity * dt
            m["vx"] *= 0.999
            m["x"] += m["vx"] * dt
            m["y"] += m["vy"] * dt
            for px, py in self._near_pegs(m["y"]):
                dx, dy = m["x"] - px, m["y"] - py
                d = math.hypot(dx, dy)
                if 0 < d < reach:
                    nx, ny = dx / d, dy / d
                    m["x"], m["y"] = px + nx * reach, py + ny * reach
                    dot = m["vx"] * nx + m["vy"] * ny
                    if dot < 0:
                        m["vx"] -= 1.55 * dot * nx
                        m["vy"] -= 1.55 * dot * ny
                        # A tiny nudge so nothing balances on top of a peg.
                        m["vx"] += self.rng.uniform(-25, 25) * SCALE
                        self._ping(t, 0.3 + 0.5 * (m["y"] - self.top) / (self.finish - self.top))
            if m["x"] < self.left + self.r:
                m["x"], m["vx"] = self.left + self.r, abs(m["vx"]) * 0.7
            elif m["x"] > self.right - self.r:
                m["x"], m["vx"] = self.right - self.r, -abs(m["vx"]) * 0.7
            if m["y"] > self.finish and not self.winner:
                self.winner = m
                self.wins[m["name"]] += 1
                self.banner = (f"{m['name']} WINS!", m["color"], 1.4)
                self.wait = 1.6
                self.events.append((t, 1.0))
        # Marbles push each other apart.
        for i, a in enumerate(self.marbles):
            for b in self.marbles[i + 1:]:
                dx, dy = b["x"] - a["x"], b["y"] - a["y"]
                d = math.hypot(dx, dy)
                if 0 < d < 2 * self.r:
                    nx, ny = dx / d, dy / d
                    push = (2 * self.r - d) / 2
                    a["x"] -= nx * push
                    a["y"] -= ny * push
                    b["x"] += nx * push
                    b["y"] += ny * push
                    rel = (b["vx"] - a["vx"]) * nx + (b["vy"] - a["vy"]) * ny
                    if rel < 0:
                        a["vx"] += rel * nx
                        a["vy"] += rel * ny
                        b["vx"] -= rel * nx
                        b["vy"] -= rel * ny

    def draw(self, image):
        draw = ImageDraw.Draw(image)
        leader = max(self.marbles, key=lambda m: m["y"])
        for m in sorted(self.marbles, key=lambda m: m is leader):
            r = self.r
            x, y = m["x"], m["y"]
            if m is leader and not self.winner:
                g = r + 7 * SCALE
                draw.ellipse((x - g, y - g, x + g, y + g), outline=(255, 255, 255), width=3 * SCALE)
            draw.ellipse((x - r, y - r, x + r, y + r), fill=m["color"])
            h = r * 0.38
            draw.ellipse((x - r * 0.45 - h, y - r * 0.45 - h, x - r * 0.45 + h, y - r * 0.45 + h),
                         fill=tuple(min(255, c + 90) for c in m["color"]))
        _hud(draw, f"MARBLE RACE  ROUND {self.round}", self.w, HUD_TOP * SCALE, 40 * SCALE,
             (255, 230, 0))
        # Tally: one coloured dot and the win count per marble.
        slot = (self.right - self.left) / len(MARBLES)
        font = _font(30 * SCALE)
        for k, (name, color) in enumerate(MARBLES):
            cx = self.left + slot * (k + 0.5)
            y = (HUD_TOP + 70) * SCALE
            s = 14 * SCALE
            draw.ellipse((cx - s - 26 * SCALE, y - s + 20 * SCALE, cx + s - 26 * SCALE,
                          y + s + 20 * SCALE), fill=color)
            draw.text((cx - 4 * SCALE, y), str(self.wins[name]), font=font, fill=(255, 255, 255),
                      stroke_width=3 * SCALE, stroke_fill=(0, 0, 0))
        if self.banner:
            text, color, _ = self.banner
            _hud(draw, text, self.w, self.h * 0.42, 92 * SCALE, color)

    def frames(self, seconds, fps=FPS, substeps=6):
        dt = 1.0 / fps / substeps
        for frame in range(int(round(seconds * fps))):
            for s in range(substeps):
                self.step(frame / fps + s * dt, dt)
            image = self.bg.copy()
            self.draw(image)
            yield image


# ------------------------------------------------------------------ output
def make_sim(kind, w, h, seed=0):
    if kind == "ring_escape":
        return RingEscape(w * SCALE, h * SCALE, seed)
    if kind == "marble_race":
        return MarbleRace(w * SCALE, h * SCALE, seed)
    raise ValueError(f"Unknown animation {kind!r}; choose one of {', '.join(SIMS)}.")


def render_sim(kind, seconds, output, size=(1080, 960), seed=0, fps=FPS):
    """Write a silent H.264 MP4 of the animation; returns the bounce events."""
    w, h = size
    sim = make_sim(kind, w, h, seed)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
         str(output)], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for image in sim.frames(seconds, fps):
            process.stdin.write(image.reduce(SCALE).tobytes())
        process.stdin.close()
    except BrokenPipeError:
        pass
    error = process.stderr.read().decode("utf-8", "replace")
    if process.wait():
        raise RuntimeError("FFmpeg failed while writing the animation: " + error[-500:])
    return sim.events


def write_pings(events, seconds, output, rate=48000):
    """A mono WAV with a short soft "tink" at every bounce (higher pitch = later ring)."""
    import numpy as np
    total = int(seconds * rate) + rate // 2
    audio = np.zeros(total, dtype=np.float32)
    length = int(0.09 * rate)
    env = np.exp(-np.linspace(0, 7, length)).astype(np.float32)
    t = np.arange(length) / rate
    for when, pitch in events:
        start = int(when * rate)
        if start >= total:
            continue
        freq = 440 * 2 ** (pitch * 2)
        tone = (np.sin(2 * np.pi * freq * t) + 0.3 * np.sin(4 * np.pi * freq * t)) * env
        end = min(total, start + length)
        audio[start:end] += 0.22 * tone[:end - start]
    audio = np.clip(audio, -0.95, 0.95)
    output = Path(output)
    with wave.open(str(output), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes((audio * 32767).astype("<i2").tobytes())
    return output

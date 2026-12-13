"""Залипалки для нижней части ролика.

Несколько разных игр; в каждом ролике выбирается одна из включённых,
с собственными цветами и параметрами, чтобы видео не повторялись.
Кадры рисуются Pillow и сразу отдаются FFmpeg. Никаких надписей:
только картинка.

  rings    — шарики выбираются из вращающихся колец через щели
  grow     — шарик растёт от каждого удара о стенку и оставляет цветной след
  strings  — от каждого отскока к шарику тянется нитка, получается «нитяная графика»
  plinko   — шарики сыплются сквозь штырьки и копятся столбиками
  pendulum — волна маятников, которые расходятся и снова сходятся в линию
"""
import colorsys
import math
import random
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw

W, H = 1080, 960          # нижняя половина вертикального видео
FPS = 30
TAU = math.tau

GAMES = {
    "rings": "Шарики из колец",
    "grow": "Растущий шарик",
    "strings": "Нитки от отскоков",
    "plinko": "Шарики по штырькам",
    "pendulum": "Волна маятников",
}

DEFAULTS = {
    "types": list(GAMES),  # какие игры можно ставить в ролики
    "rings": 8,            # сколько колец (для «колец»)
    "gap": 40,             # ширина щели, градусы
    "spin": 1.0,           # скорость: вращение колец, маятники
    "gravity": 1.0,        # сила тяжести
    "ball_size": 1.0,      # размер шариков
    "max_balls": 12,       # максимум шариков (кольца)
    "theme": "random",     # random | neon | rainbow | mono
}

THEMES = ["neon", "rainbow", "mono"]


def settings(cfg: dict | None) -> dict:
    s = dict(DEFAULTS)
    s.update((cfg or {}).get("game") or {})
    s["types"] = [t for t in (s.get("types") or []) if t in GAMES] or list(GAMES)
    return s


def randomize(seed: int | None = None) -> dict:
    """Случайные настройки — для кнопки «Рандом» (набор игр не трогаем)."""
    r = random.Random(seed)
    return {
        "rings": r.randint(5, 12), "gap": r.randint(28, 55), "spin": round(r.uniform(0.6, 1.8), 2),
        "gravity": round(r.uniform(0.7, 1.4), 2), "ball_size": round(r.uniform(0.8, 1.4), 2),
        "max_balls": r.randint(6, 20), "theme": r.choice(THEMES),
    }


def _rgb(h: float, s: float, v: float) -> tuple[int, int, int]:
    return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h % 1.0, s, v))


def _mix(a, b, t: float):
    t = max(0.0, min(1.0, t))
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


class Base:
    substeps = 4

    def __init__(self, s: dict, r: random.Random, width: int, height: int):
        self.s, self.r = s, r
        self.w, self.h = width, height
        self.k = min(width, height) / 960  # масштаб относительно базового размера
        self.cx, self.cy = width / 2, height / 2
        theme = s["theme"]
        self.theme = r.choice(THEMES) if theme == "random" else theme
        self.hue = r.random()
        self.bg = _rgb(self.hue + 0.5, 0.45, 0.07)
        self.t = 0.0
        self.g = 900 * self.k * float(s["gravity"])
        self.ball_k = float(s["ball_size"])
        self._grid = self._make_grid()

    def color(self, i: float, n: float = 1.0):
        if self.theme == "rainbow":
            return _rgb(self.hue + i / max(1e-6, n), 0.75, 1.0)
        if self.theme == "mono":
            return _rgb(self.hue, 0.65, 0.55 + 0.45 * (1 - (i / max(1e-6, n)) % 1))
        return _rgb(self.hue + 0.12 * (int(i) % 3), 0.8, 1.0)  # neon

    def _make_grid(self) -> Image.Image:
        img = Image.new("RGB", (self.w, self.h), self.bg)
        d = ImageDraw.Draw(img)
        grid = _mix(self.bg, (255, 255, 255), 0.05)
        step = max(8, int(60 * self.k))
        for x in range(0, self.w, step):
            d.line([(x, 0), (x, self.h)], fill=grid, width=1)
        for y in range(0, self.h, step):
            d.line([(0, y), (self.w, y)], fill=grid, width=1)
        return img

    def canvas(self):
        img = self._grid.copy()
        return img, ImageDraw.Draw(img)

    def ball(self, d, x, y, rr, color):
        d.ellipse([x - rr * 1.6, y - rr * 1.6, x + rr * 1.6, y + rr * 1.6], fill=_mix(self.bg, color, 0.25))
        d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=color, outline=(255, 255, 255),
                  width=max(1, int(2 * self.k)))

    def advance(self, frames: int = 1):
        dt = 1 / FPS / self.substeps
        for _ in range(frames):
            for _ in range(self.substeps):
                self.t += dt
                self.step(dt)
            self.after_frame()

    def step(self, dt):
        pass

    def after_frame(self):
        pass


def _bounce_in_circle(b: dict, cx, cy, R) -> tuple[float, float] | None:
    """Отражает шарик от внутренней стороны круга. Возвращает точку удара
    (только при настоящем отскоке, а не когда шарик просто касается стенки)."""
    dx, dy = b["x"] - cx, b["y"] - cy
    dist = math.hypot(dx, dy) or 1e-6
    if dist + b["rad"] < R:
        return None
    nx, ny = dx / dist, dy / dist
    vn = b["vx"] * nx + b["vy"] * ny
    pen = dist + b["rad"] - R
    b["x"] -= nx * pen
    b["y"] -= ny * pen
    if vn <= 0:
        return None
    b["vx"] -= 2 * vn * nx
    b["vy"] -= 2 * vn * ny
    return cx + nx * R, cy + ny * R


def _clamp_speed(b: dict, lo: float, hi: float):
    sp = math.hypot(b["vx"], b["vy"])
    if sp < lo or sp > hi:
        f = (lo if sp < lo else hi) / (sp or 1)
        b["vx"] *= f
        b["vy"] *= f


# ---------------------------------------------------------------- кольца

class Rings(Base):
    def __init__(self, *a):
        super().__init__(*a)
        self.cy = self.h / 2
        self.balls: list[dict] = []
        self.particles: list[dict] = []
        self.next_level_at = None
        self.new_level()
        self.spawn()

    def new_level(self):
        r = self.r
        n = max(2, int(self.s["rings"]) + r.randint(-1, 1))
        r_min, r_max = 70 * self.k, min(self.w, self.h) * 0.46
        step = (r_max - r_min) / max(1, n - 1)
        spin = float(self.s["spin"])
        self.rings = []
        for i in range(n):
            speed = (0.6 + r.random() * 0.9) * spin * (1 if i % 2 == 0 else -1)
            self.rings.append({
                "r": r_min + step * i, "angle": r.random() * TAU, "speed": speed,
                "gap": math.radians(float(self.s["gap"])) * (0.85 + r.random() * 0.3),
                "color": self.color(i, n), "alive": True, "hit": -1.0,
            })
        self.next_level_at = None

    def spawn(self):
        r = self.r
        speed = (260 + r.random() * 160) * self.k
        a = r.random() * TAU
        self.balls.append({
            "x": self.cx, "y": self.cy, "vx": math.cos(a) * speed, "vy": math.sin(a) * speed,
            "rad": (13 + r.random() * 5) * self.k * self.ball_k, "color": _rgb(r.random(), 0.7, 1.0), "trail": [],
        })

    def burst(self, ring):
        for _ in range(int(28 + ring["r"] / (6 * self.k))):
            a = self.r.random() * TAU
            sp = (80 + self.r.random() * 260) * self.k
            self.particles.append({
                "x": self.cx + math.cos(a) * ring["r"], "y": self.cy + math.sin(a) * ring["r"],
                "vx": math.cos(a) * sp, "vy": math.sin(a) * sp, "life": 1.0, "color": ring["color"],
            })

    def step(self, dt):
        for ring in self.rings:
            ring["angle"] = (ring["angle"] + ring["speed"] * dt) % TAU
        alive = [ring for ring in self.rings if ring["alive"]]
        for b in self.balls:
            b["vy"] += self.g * dt
            b["x"] += b["vx"] * dt
            b["y"] += b["vy"] * dt
            dx, dy = b["x"] - self.cx, b["y"] - self.cy
            dist = math.hypot(dx, dy) or 1e-6
            ring = next((rg for rg in alive if rg["r"] > dist - b["rad"] * 0.5), None)
            if not ring or dist + b["rad"] < ring["r"]:
                continue
            ang = math.atan2(dy, dx) % TAU
            diff = abs((ang - ring["angle"] + math.pi) % TAU - math.pi)
            if diff < ring["gap"] / 2 - b["rad"] / ring["r"] * 0.5:
                ring["alive"] = False  # пролетел в щель: кольцо лопается
                alive = [rg for rg in alive if rg is not ring]
                self.burst(ring)
                if len(self.balls) < int(self.s["max_balls"]):
                    self.spawn()
                continue
            if _bounce_in_circle(b, self.cx, self.cy, ring["r"]):
                nx, ny = dx / dist, dy / dist
                push = ring["speed"] * ring["r"] * 0.08  # кольцо крутится и подталкивает шарик
                b["vx"] += -ny * push
                b["vy"] += nx * push
                ring["hit"] = self.t
            _clamp_speed(b, 380 * self.k, 1500 * self.k)

        self.balls = [b for b in self.balls if -200 < b["x"] < self.w + 200 and b["y"] < self.h + 200]
        inner = [b for b in self.balls if alive and math.hypot(b["x"] - self.cx, b["y"] - self.cy) < alive[-1]["r"]]
        if alive and not inner:
            self.spawn()
        if not alive and self.next_level_at is None:
            self.next_level_at = self.t + 1.2
        if self.next_level_at is not None and self.t >= self.next_level_at:
            self.new_level()
            self.balls = [b for b in self.balls if math.hypot(b["x"] - self.cx, b["y"] - self.cy) < self.rings[0]["r"]]
            if not self.balls:
                self.spawn()
        for p in self.particles:
            p["vy"] += self.g * 0.6 * dt
            p["x"] += p["vx"] * dt
            p["y"] += p["vy"] * dt
            p["life"] -= dt * 0.9
        self.particles = [p for p in self.particles if p["life"] > 0]

    def after_frame(self):
        for b in self.balls:
            b["trail"].append((b["x"], b["y"]))
            del b["trail"][:-8]

    def draw(self) -> Image.Image:
        img, d = self.canvas()
        k = self.k
        lw = max(3, int(7 * k))
        for ring in self.rings:
            if not ring["alive"]:
                continue
            flash = max(0.0, 1 - (self.t - ring["hit"]) / 0.25) if ring["hit"] >= 0 else 0.0
            color = _mix(ring["color"], (255, 255, 255), flash * 0.7)
            glow = _mix(self.bg, ring["color"], 0.35 + flash * 0.3)
            r = ring["r"]
            box = [self.cx - r, self.cy - r, self.cx + r, self.cy + r]
            a0 = math.degrees(ring["angle"] + ring["gap"] / 2)
            a1 = math.degrees(ring["angle"] - ring["gap"] / 2 + TAU)
            d.arc(box, a0, a1, fill=glow, width=lw * 3)
            d.arc(box, a0, a1, fill=color, width=lw)
        for p in self.particles:
            rr = 4 * k
            d.ellipse([p["x"] - rr, p["y"] - rr, p["x"] + rr, p["y"] + rr], fill=_mix(self.bg, p["color"], p["life"]))
        for b in self.balls:
            n = len(b["trail"])
            for i, (tx, ty) in enumerate(b["trail"][:-1]):
                f = (i + 1) / n
                rr = b["rad"] * (0.35 + 0.5 * f)
                d.ellipse([tx - rr, ty - rr, tx + rr, ty + rr], fill=_mix(self.bg, b["color"], f * 0.5))
            self.ball(d, b["x"], b["y"], b["rad"], b["color"])
        return img


# ---------------------------------------------------------------- растущий шарик

class Grow(Base):
    """Шарик скачет внутри круга и растёт от каждого удара, оставляя радужный след."""

    def __init__(self, *a):
        super().__init__(*a)
        self.R = min(self.w, self.h) * 0.45
        self.trail = self._grid.copy()
        self.tdraw = ImageDraw.Draw(self.trail)
        self.flash = 0.0
        self.reset()

    def reset(self):
        r = self.r
        a = r.random() * TAU
        sp = (500 + r.random() * 200) * self.k
        self.b = {"x": self.cx + r.uniform(-40, 40) * self.k, "y": self.cy - self.R * 0.4,
                  "vx": math.cos(a) * sp, "vy": math.sin(a) * sp, "rad": 14 * self.k * self.ball_k}
        self.growth = self.R * r.uniform(0.02, 0.032)
        self.hits = 0
        self.trail.paste(self._grid)
        self.flash = 1.0

    def step(self, dt):
        b = self.b
        b["vy"] += self.g * dt
        b["x"] += b["vx"] * dt
        b["y"] += b["vy"] * dt
        if _bounce_in_circle(b, self.cx, self.cy, self.R):
            self.hits += 1
            b["rad"] = min(self.R * 0.97, b["rad"] + self.growth)
            _clamp_speed(b, 520 * self.k, 1600 * self.k)
        if b["rad"] >= self.R * 0.95:
            self.reset()
        self.flash = max(0.0, self.flash - dt * 2)

    def after_frame(self):
        b = self.b
        c = _rgb(self.hue + self.hits * 0.035, 0.75, 1.0) if self.theme != "mono" else self.color(self.hits % 7, 7)
        rr = b["rad"]
        self.tdraw.ellipse([b["x"] - rr, b["y"] - rr, b["x"] + rr, b["y"] + rr],
                           outline=_mix(self.bg, c, 0.85), width=max(2, int(3 * self.k)))

    def draw(self) -> Image.Image:
        img = self.trail.copy()
        d = ImageDraw.Draw(img)
        R = self.R
        ring = _mix(self.color(0), (255, 255, 255), self.flash)
        box = [self.cx - R, self.cy - R, self.cx + R, self.cy + R]
        d.ellipse(box, outline=_mix(self.bg, ring, 0.35), width=int(18 * self.k))
        d.ellipse(box, outline=ring, width=max(3, int(6 * self.k)))
        b = self.b
        c = _rgb(self.hue + self.hits * 0.035, 0.75, 1.0) if self.theme != "mono" else self.color(self.hits % 7, 7)
        d.ellipse([b["x"] - b["rad"], b["y"] - b["rad"], b["x"] + b["rad"], b["y"] + b["rad"]],
                  fill=c, outline=(255, 255, 255), width=max(2, int(3 * self.k)))
        return img


# ---------------------------------------------------------------- нитки

class Strings(Base):
    """Каждый отскок оставляет точку, и от всех точек к шарику тянутся нитки."""

    def __init__(self, *a):
        super().__init__(*a)
        self.R = min(self.w, self.h) * 0.45
        self.balls = []
        n = self.r.choice([1, 1, 2, 3])
        for i in range(n):
            a = self.r.random() * TAU
            sp = (450 + self.r.random() * 250) * self.k
            self.balls.append({"x": self.cx + self.r.uniform(-80, 80) * self.k, "y": self.cy - self.R * 0.3,
                               "vx": math.cos(a) * sp, "vy": math.sin(a) * sp,
                               "rad": 15 * self.k * self.ball_k, "pts": [], "color": self.color(i * 1.7, n)})
        self.limit = self.r.randint(40, 70)

    def step(self, dt):
        for b in self.balls:
            b["vy"] += self.g * dt
            b["x"] += b["vx"] * dt
            b["y"] += b["vy"] * dt
            hit = _bounce_in_circle(b, self.cx, self.cy, self.R)
            if hit:
                b["pts"].append(hit)
                _clamp_speed(b, 500 * self.k, 1500 * self.k)
                if len(b["pts"]) > self.limit:
                    b["pts"].clear()

    def draw(self) -> Image.Image:
        img, d = self.canvas()
        R = self.R
        box = [self.cx - R, self.cy - R, self.cx + R, self.cy + R]
        d.ellipse(box, outline=_mix(self.bg, self.color(0), 0.6), width=max(3, int(5 * self.k)))
        for b in self.balls:
            n = len(b["pts"])
            for i, (px, py) in enumerate(b["pts"]):
                c = _rgb(self.hue + i / max(1, self.limit), 0.7, 1.0) if self.theme == "rainbow" else b["color"]
                d.line([(px, py), (b["x"], b["y"])], fill=_mix(self.bg, c, 0.35 + 0.65 * (i + 1) / n),
                       width=max(1, int(2 * self.k)))
                d.ellipse([px - 4 * self.k, py - 4 * self.k, px + 4 * self.k, py + 4 * self.k], fill=c)
        for b in self.balls:
            self.ball(d, b["x"], b["y"], b["rad"], b["color"])
        return img


# ---------------------------------------------------------------- штырьки

class Plinko(Base):
    """Шарики сыплются сверху, отскакивают от штырьков и копятся столбиками внизу."""
    substeps = 3

    def __init__(self, *a):
        super().__init__(*a)
        r = self.r
        self.peg_r = 7 * self.k
        rows = r.randint(9, 12)
        top, bottom = self.h * 0.1, self.h * 0.7
        self.dy = (bottom - top) / rows
        self.dx = self.dy * 1.15
        self.pegs = []
        for row in range(rows):
            cols = row + 3
            y = top + row * self.dy + self.dy
            for c in range(cols):
                x = self.cx + (c - (cols - 1) / 2) * self.dx
                self.pegs.append((x, y))
        self.n_bins = rows + 3  # корзинки ровно под нижним рядом штырьков
        self.bin_w = self.dx
        self.bins_x0 = self.cx - self.n_bins * self.bin_w / 2
        self.bins_top = bottom + self.dy * 0.6
        self.bins = [0] * self.n_bins
        self.cap = int((self.h - self.bins_top) / (5 * self.k * self.ball_k + 1)) or 1
        self.balls: list[dict] = []
        self.spawn_every = r.uniform(0.12, 0.22)
        self.next_spawn = 0.0
        self.hit = {}

    def step(self, dt):
        if self.t >= self.next_spawn:
            self.next_spawn = self.t + self.spawn_every
            self.balls.append({"x": self.cx + self.r.uniform(-6, 6) * self.k, "y": self.h * 0.03,
                               "vx": self.r.uniform(-30, 30) * self.k, "vy": 0.0,
                               "rad": 8 * self.k * self.ball_k, "color": self.color(self.r.random() * 3, 3)})
        g = self.g * 0.8
        keep = []
        for b in self.balls:
            b["vy"] += g * dt
            b["vx"] *= 0.992  # гасим боковой разлёт, иначе всё копится по краям
            b["x"] += b["vx"] * dt
            b["y"] += b["vy"] * dt
            rr = b["rad"] + self.peg_r
            for i, (px, py) in enumerate(self.pegs):
                if abs(px - b["x"]) > rr or abs(py - b["y"]) > rr:
                    continue
                dx, dy = b["x"] - px, b["y"] - py
                dist = math.hypot(dx, dy) or 1e-6
                if dist < rr:
                    nx, ny = dx / dist, dy / dist
                    vn = b["vx"] * nx + b["vy"] * ny
                    if vn < 0:
                        b["vx"] -= 1.3 * vn * nx
                        b["vy"] -= 1.3 * vn * ny
                        b["vx"] += self.r.uniform(-12, 12) * self.k
                    b["x"] += nx * (rr - dist)
                    b["y"] += ny * (rr - dist)
                    self.hit[i] = self.t
            # стенки по краям поля, чтобы шарики не улетали в сторону
            left, right = self.bins_x0 + b["rad"], self.bins_x0 + self.n_bins * self.bin_w - b["rad"]
            if b["x"] < left or b["x"] > right:
                b["x"] = min(max(b["x"], left), right)
                b["vx"] = -b["vx"] * 0.5
            if b["y"] >= self.bins_top:
                idx = int((b["x"] - self.bins_x0) // self.bin_w)
                self.bins[max(0, min(self.n_bins - 1, idx))] += 1
                continue
            keep.append(b)
        self.balls = keep
        if max(self.bins) >= self.cap:
            self.bins = [0] * self.n_bins

    def draw(self) -> Image.Image:
        img, d = self.canvas()
        k = self.k
        peg = self.color(0)
        for i, (px, py) in enumerate(self.pegs):
            f = max(0.0, 1 - (self.t - self.hit.get(i, -9)) / 0.2)
            c = _mix(_mix(self.bg, peg, 0.7), (255, 255, 255), f)
            r = self.peg_r * (1 + 0.5 * f)
            d.ellipse([px - r, py - r, px + r, py + r], fill=c)
        wall = _mix(self.bg, peg, 0.4)
        x_end = self.bins_x0 + self.n_bins * self.bin_w
        for x in (self.bins_x0, x_end):
            d.line([(x, self.pegs[-1][1] - self.dy * 4), (x, self.h)], fill=wall, width=max(2, int(3 * k)))
        unit = (self.h - self.bins_top) / self.cap
        for i, n in enumerate(self.bins):
            x0 = self.bins_x0 + i * self.bin_w
            c = self.color(i, self.n_bins) if self.theme != "neon" else self.color(i % 3)
            if n:
                d.rounded_rectangle([x0 + 3 * k, self.h - n * unit, x0 + self.bin_w - 3 * k, self.h],
                                    radius=int(4 * k), fill=c)
            d.line([(x0, self.bins_top), (x0, self.h)], fill=_mix(self.bg, peg, 0.4), width=max(1, int(2 * k)))
        d.line([(self.bins_x0 + self.n_bins * self.bin_w, self.bins_top), (self.bins_x0 + self.n_bins * self.bin_w, self.h)],
               fill=_mix(self.bg, peg, 0.4), width=max(1, int(2 * k)))
        for b in self.balls:
            rr = b["rad"]
            d.ellipse([b["x"] - rr, b["y"] - rr, b["x"] + rr, b["y"] + rr], fill=b["color"])
        return img


# ---------------------------------------------------------------- маятники

class Pendulum(Base):
    """Маятники разной длины: расходятся змейкой и через цикл снова встают в линию."""
    substeps = 1

    def __init__(self, *a):
        super().__init__(*a)
        r = self.r
        self.n = r.randint(14, 22)
        self.cycle = r.uniform(24, 40) / max(0.3, float(self.s["spin"]))
        self.base = r.randint(14, 20)
        self.amp = math.radians(r.uniform(28, 40))
        self.top = self.h * 0.13  # ниже заголовка, который стоит на стыке
        self.trails = [[] for _ in range(self.n)]

    def positions(self):
        out = []
        L_max = self.h * 0.8
        for i in range(self.n):
            osc = (self.base + i) / self.cycle  # колебаний в секунду
            L = L_max * (self.base / (self.base + i)) ** 2  # длиннее маятник — медленнее
            ang = self.amp * math.cos(TAU * osc * self.t)
            px = self.cx + (i - (self.n - 1) / 2) * 6 * self.k
            out.append((px, self.top, px + L * math.sin(ang), self.top + L * math.cos(ang)))
        return out

    def after_frame(self):
        for tr, (_, _, x, y) in zip(self.trails, self.positions()):
            tr.append((x, y))
            del tr[:-10]

    def draw(self) -> Image.Image:
        img, d = self.canvas()
        k = self.k
        rr = 13 * k * self.ball_k
        for i, ((px, py, x, y), tr) in enumerate(zip(self.positions(), self.trails)):
            c = _rgb(self.hue + i / self.n * 0.8, 0.75, 1.0) if self.theme != "mono" else self.color(i, self.n)
            d.line([(px, py), (x, y)], fill=_mix(self.bg, c, 0.35), width=max(1, int(2 * k)))
            for j, (tx, ty) in enumerate(tr[:-1]):
                f = (j + 1) / len(tr)
                r2 = rr * 0.6 * f
                d.ellipse([tx - r2, ty - r2, tx + r2, ty + r2], fill=_mix(self.bg, c, f * 0.5))
            self.ball(d, x, y, rr, c)
        d.line([(self.cx - 80 * k, self.top), (self.cx + 80 * k, self.top)], fill=(200, 200, 210), width=int(4 * k))
        return img


CLASSES = {"rings": Rings, "grow": Grow, "strings": Strings, "plinko": Plinko, "pendulum": Pendulum}


def make(cfg: dict | None = None, seed: int | None = None, size: tuple[int, int] = (W, H), kind: str | None = None):
    s = settings(cfg)
    r = random.Random(seed)
    kind = kind if kind in CLASSES else r.choice(s["types"])
    g = CLASSES[kind](s, r, *size)
    g.kind = kind
    return g


def render_video(dest: Path, seconds: float, cfg: dict | None = None, seed: int | None = None,
                 size: tuple[int, int] = (W, H), kind: str | None = None) -> Path:
    """Видео игры нужной длины (без звука)."""
    g = make(cfg, seed, size, kind)
    frames = max(1, int(math.ceil(seconds * FPS)) + FPS // 2)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{size[0]}x{size[1]}", "-r", str(FPS), "-i", "pipe:0",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(dest)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for _ in range(frames):
            g.advance()
            proc.stdin.write(g.draw().tobytes())
        proc.stdin.close()
    except BrokenPipeError:
        pass
    err = proc.stderr.read().decode(errors="replace")
    if proc.wait() != 0:
        raise RuntimeError("FFmpeg (игра): " + (err.strip().splitlines() or ["ошибка"])[-1])
    return dest


def render_still(dest: Path, cfg: dict | None = None, seed: int | None = None, at: float = 4.0,
                 size: tuple[int, int] = (W, H), kind: str | None = None) -> Path:
    """Один кадр игры — для предпросмотра."""
    g = make(cfg, seed, size, kind)
    g.advance(int(at * FPS))
    dest.parent.mkdir(parents=True, exist_ok=True)
    g.draw().save(dest)
    return dest

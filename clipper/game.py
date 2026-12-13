"""Залипалка: шарики выбираются из вращающихся колец через щели.

Каждый ролик получает свою случайную игру (цвета, число колец, скорость),
чтобы видео не были одинаковыми. Кадры рисуются Pillow и сразу
отдаются FFmpeg, файл получается нужной длины.
"""
import colorsys
import math
import random
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import overlays

W, H = 1080, 960          # нижняя половина вертикального видео
FPS = 30
SUBSTEPS = 4
TAU = math.tau

DEFAULTS = {
    "rings": 8,            # сколько колец
    "gap": 40,             # ширина щели, градусы
    "spin": 1.0,           # скорость вращения колец
    "gravity": 1.0,        # сила тяжести
    "ball_size": 1.0,      # размер шарика
    "max_balls": 12,       # максимум шариков на экране
    "theme": "random",     # random | neon | rainbow | mono
    "caption": "",          # подпись внизу игры (необязательно)
}

THEMES = ["neon", "rainbow", "mono"]


def settings(cfg: dict | None) -> dict:
    s = dict(DEFAULTS)
    s.update((cfg or {}).get("game") or {})
    return s


def randomize(seed: int | None = None) -> dict:
    """Случайные настройки — для кнопки «Рандом»."""
    r = random.Random(seed)
    return {
        "rings": r.randint(5, 12), "gap": r.randint(28, 55), "spin": round(r.uniform(0.6, 1.8), 2),
        "gravity": round(r.uniform(0.7, 1.4), 2), "ball_size": round(r.uniform(0.8, 1.4), 2),
        "max_balls": r.randint(6, 20), "theme": r.choice(THEMES),
    }


def _rgb(h: float, s: float, v: float) -> tuple[int, int, int]:
    return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h % 1.0, s, v))


def _mix(a, b, t: float):
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


class Game:
    def __init__(self, cfg: dict | None = None, seed: int | None = None, width: int = W, height: int = H):
        self.s = settings(cfg)
        self.r = random.Random(seed)
        self.w, self.h = width, height
        self.cx, self.cy = width / 2, height / 2 + height * 0.03
        self.k = min(width, height) / 960  # масштаб относительно базового размера
        theme = self.s["theme"]
        self.theme = self.r.choice(THEMES) if theme == "random" else theme
        self.hue = self.r.random()
        self.bg = _rgb(self.hue + 0.5, 0.45, 0.07)
        self.escaped = 0
        self.level = 0
        self.t = 0.0
        self.next_level_at = None
        self.balls: list[dict] = []
        self.particles: list[dict] = []
        self.font = self._font(int(46 * self.k))
        self.small = self._font(int(30 * self.k))
        self.new_level()
        self.spawn()

    def _font(self, size: int):
        try:
            f = ImageFont.truetype(str(overlays.FONT_DIR / "Montserrat.ttf"), size)
            try:
                f.set_variation_by_name("Black")
            except Exception:
                pass
            return f
        except Exception:
            return ImageFont.load_default()

    # ---------- уровни и шарики ----------

    def ring_color(self, i: int, n: int):
        if self.theme == "rainbow":
            return _rgb(self.hue + i / max(1, n), 0.75, 1.0)
        if self.theme == "mono":
            return _rgb(self.hue, 0.65, 0.55 + 0.45 * (1 - i / max(1, n)))
        return _rgb(self.hue + 0.12 * (i % 3), 0.8, 1.0)  # neon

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
                "color": self.ring_color(i, n), "alive": True, "hit": -1.0,
            })
        self.level += 1
        self.next_level_at = None

    def spawn(self, x=None, y=None):
        r = self.r
        speed = (260 + r.random() * 160) * self.k
        a = r.random() * TAU
        self.balls.append({
            "x": self.cx if x is None else x, "y": self.cy if y is None else y,
            "vx": math.cos(a) * speed, "vy": math.sin(a) * speed,
            "rad": (13 + r.random() * 5) * self.k * float(self.s["ball_size"]),
            "color": _rgb(r.random(), 0.7, 1.0), "trail": [],
        })

    def burst(self, ring):
        for _ in range(int(28 + ring["r"] / (6 * self.k))):
            a = self.r.random() * TAU
            sp = (80 + self.r.random() * 260) * self.k
            self.particles.append({
                "x": self.cx + math.cos(a) * ring["r"], "y": self.cy + math.sin(a) * ring["r"],
                "vx": math.cos(a) * sp, "vy": math.sin(a) * sp, "life": 1.0, "color": ring["color"],
            })

    # ---------- физика ----------

    def step(self, dt: float):
        self.t += dt
        g = 900 * self.k * float(self.s["gravity"])
        for ring in self.rings:
            ring["angle"] = (ring["angle"] + ring["speed"] * dt) % TAU
        alive = [ring for ring in self.rings if ring["alive"]]

        for b in self.balls:
            b["vy"] += g * dt
            b["x"] += b["vx"] * dt
            b["y"] += b["vy"] * dt
            dx, dy = b["x"] - self.cx, b["y"] - self.cy
            dist = math.hypot(dx, dy) or 1e-6
            # ближайшее живое кольцо снаружи шарика
            ring = next((rg for rg in alive if rg["r"] > dist - b["rad"] * 0.5), None)
            if not ring or dist + b["rad"] < ring["r"]:
                continue
            ang = math.atan2(dy, dx) % TAU
            diff = abs((ang - ring["angle"] + math.pi) % TAU - math.pi)
            if diff < ring["gap"] / 2 - b["rad"] / ring["r"] * 0.5:
                # пролетает в щель: кольцо лопается
                ring["alive"] = False
                alive = [rg for rg in alive if rg is not ring]
                self.escaped += 1
                self.burst(ring)
                if len(self.balls) < int(self.s["max_balls"]):
                    self.spawn()
                continue
            nx, ny = dx / dist, dy / dist
            vn = b["vx"] * nx + b["vy"] * ny
            if vn > 0:  # летит наружу — отражаем
                b["vx"] -= 2 * vn * nx
                b["vy"] -= 2 * vn * ny
                # кольцо крутится: немного подталкиваем шарик вдоль него
                tx, ty = -ny, nx
                push = ring["speed"] * ring["r"] * 0.08
                b["vx"] += tx * push
                b["vy"] += ty * push
                ring["hit"] = self.t
            pen = dist + b["rad"] - ring["r"]
            b["x"] -= nx * pen
            b["y"] -= ny * pen
            sp = math.hypot(b["vx"], b["vy"])
            lo, hi = 380 * self.k, 1500 * self.k  # не даём шарику «устать» или разогнаться
            if sp < lo or sp > hi:
                f = (lo if sp < lo else hi) / (sp or 1)
                b["vx"] *= f
                b["vy"] *= f

        # шарики, улетевшие за экран, убираем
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
            p["vy"] += g * 0.6 * dt
            p["x"] += p["vx"] * dt
            p["y"] += p["vy"] * dt
            p["life"] -= dt * 0.9
        self.particles = [p for p in self.particles if p["life"] > 0]

    def advance(self, frames: int = 1):
        dt = 1 / FPS / SUBSTEPS
        for _ in range(frames):
            for _ in range(SUBSTEPS):
                self.step(dt)
            for b in self.balls:
                b["trail"].append((b["x"], b["y"]))
                del b["trail"][:-8]

    # ---------- отрисовка ----------

    def draw(self) -> Image.Image:
        img = Image.new("RGB", (self.w, self.h), self.bg)
        d = ImageDraw.Draw(img)
        k = self.k
        grid = _mix(self.bg, (255, 255, 255), 0.05)
        for x in range(0, self.w, int(60 * k)):
            d.line([(x, 0), (x, self.h)], fill=grid, width=1)
        for y in range(0, self.h, int(60 * k)):
            d.line([(0, y), (self.w, y)], fill=grid, width=1)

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
            c = _mix(self.bg, p["color"], max(0.0, p["life"]))
            rr = 4 * k
            d.ellipse([p["x"] - rr, p["y"] - rr, p["x"] + rr, p["y"] + rr], fill=c)

        for b in self.balls:
            n = len(b["trail"])
            for i, (tx, ty) in enumerate(b["trail"][:-1]):
                f = (i + 1) / n
                rr = b["rad"] * (0.35 + 0.5 * f)
                d.ellipse([tx - rr, ty - rr, tx + rr, ty + rr], fill=_mix(self.bg, b["color"], f * 0.5))
            rr = b["rad"]
            d.ellipse([b["x"] - rr * 1.6, b["y"] - rr * 1.6, b["x"] + rr * 1.6, b["y"] + rr * 1.6],
                      fill=_mix(self.bg, b["color"], 0.25))
            d.ellipse([b["x"] - rr, b["y"] - rr, b["x"] + rr, b["y"] + rr], fill=b["color"],
                      outline=(255, 255, 255), width=max(1, int(2 * k)))

        left = sum(1 for ring in self.rings if ring["alive"])
        cap = str(self.s.get("caption") or "")
        if cap:
            tw = d.textlength(cap, font=self.small)
            d.text(((self.w - tw) / 2, self.h - 70 * k), cap, font=self.small, fill=(255, 255, 255),
                   stroke_width=max(1, int(3 * k)), stroke_fill=(0, 0, 0))
        txt = f"выбрались: {self.escaped}"
        d.text((30 * k, self.h - 76 * k), txt, font=self.small, fill=(255, 230, 80),
               stroke_width=max(1, int(4 * k)), stroke_fill=(0, 0, 0))
        info = f"колец: {left}"
        tw = d.textlength(info, font=self.small)
        d.text((self.w - tw - 30 * k, self.h - 66 * k), info, font=self.small, fill=(220, 220, 230),
               stroke_width=max(1, int(3 * k)), stroke_fill=(0, 0, 0))
        return img


def render_video(dest: Path, seconds: float, cfg: dict | None = None, seed: int | None = None,
                 size: tuple[int, int] = (W, H)) -> Path:
    """Видео игры нужной длины (без звука)."""
    g = Game(cfg, seed, *size)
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
                 size: tuple[int, int] = (W, H)) -> Path:
    """Один кадр игры — для предпросмотра."""
    g = Game(cfg, seed, *size)
    g.advance(int(at * FPS))
    dest.parent.mkdir(parents=True, exist_ok=True)
    g.draw().save(dest)
    return dest

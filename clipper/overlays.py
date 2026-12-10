"""Картинки-наложения: заголовок на стыке и сообщение из чата Twitch (с цветными эмодзи)."""
import hashlib
import re
import sys
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
if getattr(sys, "frozen", False):
    FONT_DIR = Path(getattr(sys, "_MEIPASS", ".")) / "assets" / "fonts"

EMOJI_FONTS = [
    r"C:\Windows\Fonts\seguiemj.ttf",
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/System/Library/Fonts/Apple Color Emoji.ttc",
]
EMOJI_RE = re.compile(
    "([\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF\u203C\u2049\u2122\u2139"
    "\u2194-\u21AA\u3030\u303D\u3297\u3299\U0001F1E6-\U0001F1FF][\uFE0F\u200D\U0001F3FB-\U0001F3FF"
    "\U0001F000-\U0001FAFF\u2600-\u27BF]*)"
)

STYLES = {
    "yellow": {"fill": (255, 229, 0), "stroke": (0, 0, 0), "glow": None, "label": "Жёлтый с обводкой"},
    "white": {"fill": (255, 255, 255), "stroke": (0, 0, 0), "glow": None, "label": "Белый с обводкой"},
    "green": {"fill": (140, 255, 90), "stroke": (10, 40, 0), "glow": (60, 255, 40), "label": "Зелёный со свечением"},
    "red": {"fill": (255, 70, 70), "stroke": (0, 0, 0), "glow": (255, 30, 30), "label": "Красный со свечением"},
    "pink": {"fill": (255, 120, 220), "stroke": (40, 0, 30), "glow": (255, 60, 200), "label": "Розовый со свечением"},
}

# цвета ников, как в чате Twitch
NICK_COLORS = ["#FF4500", "#1E90FF", "#9ACD32", "#FF69B4", "#DAA520", "#8A2BE2", "#00FF7F", "#FF7F50",
               "#5F9EA0", "#D2691E", "#2E8B57", "#B22222"]


@lru_cache(maxsize=32)
def text_font(size: int, weight: str = "Black") -> ImageFont.FreeTypeFont:
    path = FONT_DIR / "Montserrat.ttf"
    try:
        f = ImageFont.truetype(str(path), size)
        try:
            f.set_variation_by_name(weight)
        except Exception:
            pass
        return f
    except OSError:
        for fallback in (r"C:\Windows\Fonts\ariblk.ttf", r"C:\Windows\Fonts\arialbd.ttf",
                         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
            if Path(fallback).exists():
                return ImageFont.truetype(fallback, size)
        return ImageFont.load_default(size)


@lru_cache(maxsize=1)
def _emoji_font_path():
    for p in EMOJI_FONTS:
        if Path(p).exists():
            return p
    return None


@lru_cache(maxsize=256)
def emoji_image(seq: str, height: int):
    """Рисует эмодзи отдельно (цветные шрифты бывают только фиксированного размера) и масштабирует."""
    path = _emoji_font_path()
    if not path:
        return None
    font = None
    for size in (height, 109, 136, 72):
        try:
            font = ImageFont.truetype(path, size)
            break
        except OSError:
            continue
    if font is None:
        return None
    try:
        box = font.getbbox(seq)
        w, h = max(1, box[2] - box[0]), max(1, box[3] - box[1])
        img = Image.new("RGBA", (w + 16, h + 16), (0, 0, 0, 0))
        ImageDraw.Draw(img).text((8 - box[0], 8 - box[1]), seq, font=font, embedded_color=True)
    except Exception:
        return None
    bbox = img.getbbox()
    if not bbox:
        return None
    img = img.crop(bbox)
    scale = height / img.height
    return img.resize((max(1, round(img.width * scale)), height), Image.LANCZOS)


def _runs(text: str):
    """Делит строку на куски: обычный текст и эмодзи."""
    out = []
    for part in EMOJI_RE.split(text):
        if not part:
            continue
        out.append(("emoji" if EMOJI_RE.fullmatch(part) else "text", part))
    return out


def _line_width(line: str, font, emoji_h: int) -> int:
    w = 0
    for kind, part in _runs(line):
        if kind == "emoji":
            img = emoji_image(part, emoji_h)
            w += (img.width + 6) if img else 0
        else:
            w += int(font.getlength(part))
    return w


def _wrap(text: str, font, max_w: int, emoji_h: int, max_lines: int) -> list[str]:
    lines = []
    for para in text.split("\n"):
        words, cur = para.split(), ""
        for word in words:
            test = (cur + " " + word).strip()
            if _line_width(test, font, emoji_h) <= max_w or not cur:
                cur = test
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines if len(lines) <= max_lines else []


def _draw_line(canvas, draw, x, y, line, font, emoji_h, fill, stroke, stroke_w):
    asc = font.getmetrics()[0]
    for kind, part in _runs(line):
        if kind == "emoji":
            img = emoji_image(part, emoji_h)
            if img:
                canvas.alpha_composite(img, (int(x), int(y + (asc - emoji_h) * 0.55)))
                x += img.width + 6
        else:
            draw.text((x, y), part, font=font, fill=fill, stroke_width=stroke_w, stroke_fill=stroke)
            x += font.getlength(part)


def render_title(text: str, style: str = "yellow", width: int = 1080, max_size: int = 86,
                 uppercase: bool = True) -> Image.Image | None:
    text = (text or "").strip()
    if not text:
        return None
    if uppercase:
        text = text.upper()
    st = STYLES.get(style, STYLES["yellow"])
    max_w = width - 70
    size, lines, font = max_size, [], None
    for max_lines, min_size in ((1, int(max_size * 0.72)), (2, 46), (3, 34)):
        size = max_size
        while size >= min_size:
            font = text_font(size)
            lines = _wrap(text, font, max_w, int(size * 0.95), max_lines)
            if lines:
                break
            size -= 4
        if lines:
            break
    if not lines:
        lines = [text]
    stroke_w = max(3, size // 12)
    line_h = int(size * 1.12)
    emoji_h = int(size * 0.95)
    pad = 40
    h = line_h * len(lines) + pad * 2
    canvas = Image.new("RGBA", (width, h), (0, 0, 0, 0))

    def paint(target, fill, stroke, sw):
        d = ImageDraw.Draw(target)
        for i, line in enumerate(lines):
            lw = _line_width(line, font, emoji_h)
            _draw_line(target, d, (width - lw) / 2, pad + i * line_h, line, font, emoji_h, fill, stroke, sw)

    if st["glow"]:
        glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(glow)
        for i, line in enumerate(lines):
            lw = _line_width(line, font, emoji_h)
            d.text(((width - lw) / 2, pad + i * line_h), EMOJI_RE.sub("", line), font=font,
                   fill=st["glow"] + (255,), stroke_width=stroke_w * 3, stroke_fill=st["glow"] + (255,))
        glow = glow.filter(ImageFilter.GaussianBlur(14))
        canvas.alpha_composite(glow)
        canvas.alpha_composite(glow)
    paint(canvas, st["fill"], st["stroke"], stroke_w)
    return canvas.crop(canvas.getbbox() or (0, 0, width, h))


def nick_color(nick: str) -> str:
    return NICK_COLORS[int(hashlib.md5(nick.lower().encode()).hexdigest(), 16) % len(NICK_COLORS)]


def render_chat(nick: str, message: str, width: int = 1080, color: str | None = None,
                size: int = 40) -> Image.Image | None:
    nick, message = (nick or "").strip(), (message or "").strip()
    if not message:
        return None
    color = color or (nick_color(nick) if nick else "#FFFFFF")
    bold, regular = text_font(size, "Bold"), text_font(size, "Medium")
    emoji_h = int(size * 0.95)
    max_w = width - 120
    prefix = f"{nick}: " if nick else ""
    first_indent = int(bold.getlength(prefix))
    # перенос строк с учётом ника в первой строке
    lines, cur, avail = [], "", max_w - first_indent
    for word in message.split():
        test = (cur + " " + word).strip()
        if _line_width(test, regular, emoji_h) <= avail or not cur:
            cur = test
        else:
            lines.append(cur)
            cur, avail = word, max_w
    lines.append(cur)
    lines = lines[:5]
    line_h = int(size * 1.32)
    pad_x, pad_y = 28, 18
    text_w = max(first_indent + _line_width(lines[0], regular, emoji_h),
                 *[_line_width(l, regular, emoji_h) for l in lines[1:]] or [0])
    box_w, box_h = int(text_w + pad_x * 2), int(line_h * len(lines) + pad_y * 2 - (line_h - size * 1.1))
    canvas = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((0, 0, box_w - 1, box_h - 1), radius=14, fill=(14, 14, 18, 225))
    y = pad_y
    if prefix:
        d.text((pad_x, y), nick, font=bold, fill=color)
        d.text((pad_x + bold.getlength(nick), y), ": ", font=bold, fill=(255, 255, 255))
    for i, line in enumerate(lines):
        x = pad_x + (first_indent if i == 0 else 0)
        _draw_line(canvas, d, x, y, line, regular, emoji_h, (255, 255, 255), None, 0)
        y += line_h
    return canvas


def compose(title_img, chat_img, gap: int = 14) -> Image.Image | None:
    """Склеивает заголовок и плашку чата в один блок (заголовок сверху)."""
    parts = [p for p in (title_img, chat_img) if p is not None]
    if not parts:
        return None
    w = max(p.width for p in parts)
    h = sum(p.height for p in parts) + gap * (len(parts) - 1)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    y = 0
    for p in parts:
        out.alpha_composite(p, ((w - p.width) // 2, y))
        y += p.height + gap
    return out

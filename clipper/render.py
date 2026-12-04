"""Сборка вертикального видео 1080x1920 через FFmpeg: фон/раскладка, баннер, субтитры."""
import json
import subprocess
from pathlib import Path

W, H = 1080, 1920


def probe_size(video: Path) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "json", str(video)],
        check=True, capture_output=True, text=True,
    ).stdout
    s = json.loads(out)["streams"][0]
    return int(s["width"]), int(s["height"])


def _even(x: float) -> int:
    return max(2, int(x) // 2 * 2)


def _layout_blur() -> str:
    return (
        f"[0:v]split[a][b];"
        f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
        f"boxblur=25:2,eq=brightness=-0.12[bg];"
        f"[b]scale={W}:-2[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2[v0]"
    )


def _layout_split(src_w: int, src_h: int, cfg: dict) -> str:
    cam = cfg["webcam"]
    top_h = _even(H * float(cfg.get("webcam_height_share", 0.4)))
    bot_h = H - top_h

    cw, ch = _even(src_w * cam["w"]), _even(src_h * cam["h"])
    cx, cy = int(src_w * cam["x"]), int(src_h * cam["y"])

    gw = min(src_w, _even(src_h * W / bot_h))
    gx = int((src_w - gw) * float(cfg.get("game_center_x", 0.5)))

    return (
        f"[0:v]split[a][b];"
        f"[a]crop={cw}:{ch}:{cx}:{cy},scale={W}:{top_h}:force_original_aspect_ratio=increase,"
        f"crop={W}:{top_h}[cam];"
        f"[b]crop={gw}:{src_h}:{gx}:0,scale={W}:{bot_h}:force_original_aspect_ratio=increase,"
        f"crop={W}:{bot_h}[game];"
        f"[cam][game]vstack[v0]"
    )


def _encoder_args(encoder: str) -> list[str]:
    if encoder == "h264_amf":  # видеокарты AMD (например RX 570) на Windows
        return ["-c:v", "h264_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "20", "-qp_p", "22"]
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "21"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]


def render(src: Path, out: Path, cfg: dict, banner: Path | None, subs: Path | None) -> Path:
    src_w, src_h = probe_size(src)
    if cfg.get("layout") == "split":
        graph = _layout_split(src_w, src_h, cfg["split"])
    else:
        graph = _layout_blur()

    inputs = ["-i", str(src.resolve())]
    last = "v0"
    if banner:
        b = cfg["banner"]
        margin = int(b.get("margin", 120))
        y = str(margin) if b.get("position", "top") == "top" else f"H-h-{margin}"
        inputs += ["-i", str(banner.resolve())]
        graph += f";[1:v]scale={int(b.get('width', 900))}:-1[bn];[{last}][bn]overlay=(W-w)/2:{y}[v1]"
        last = "v1"
    if subs:
        # путь к .ass указываем относительно рабочей папки: так нет проблем с C:\ на Windows
        graph += f";[{last}]ass={subs.name}[v2]"
        last = "v2"
    graph += f";[{last}]format=yuv420p[vout]"

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", *inputs,
        "-filter_complex", graph, "-map", "[vout]", "-map", "0:a?",
        *_encoder_args(cfg.get("encoder", "libx264")),
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
        str(out.resolve()),
    ]
    r = subprocess.run(cmd, cwd=str(subs.parent) if subs else None, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("FFmpeg: " + (r.stderr.strip().splitlines() or ["неизвестная ошибка"])[-1])
    return out

"""Запись чата Twitch, пока программа открыта.

Подключение как обычный анонимный зритель (только чтение, без входа в аккаунт)
через официальный чат-сервер Twitch. Сообщения складываются в
output/chat/<канал>/<ГГГГ-ММ-ДД>.jsonl: {"t": unix-время, "nick", "text", "color"}.
Потом по времени записи стрима из них берутся сообщения для роликов
и всплески активности чата.
"""
import json
import os
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

URL = "wss://irc-ws.chat.twitch.tv:443"


def _sslopt() -> dict:
    ca = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE")
    if not ca:
        try:
            import certifi
            ca = certifi.where()
        except Exception:
            ca = None
    return {"ca_certs": ca} if ca else {}


def _parse(line: str) -> tuple[str, dict] | None:
    """PRIVMSG с тегами -> (канал, сообщение)."""
    tags = {}
    if line.startswith("@"):
        raw, _, line = line[1:].partition(" ")
        for kv in raw.split(";"):
            k, _, v = kv.partition("=")
            tags[k] = v
    parts = line.split(" ", 3)
    if len(parts) < 4 or parts[1] != "PRIVMSG":
        return None
    nick = tags.get("display-name") or parts[0].lstrip(":").split("!")[0]
    text = parts[3].split(":", 1)[1] if ":" in parts[3] else ""
    if text.startswith("\x01ACTION "):
        text = text[8:].rstrip("\x01")
    ts = int(tags.get("tmi-sent-ts") or time.time() * 1000) / 1000
    return parts[2].lstrip("#").lower(), {"t": round(ts, 2), "nick": nick, "text": text, "color": tags.get("color", "")}


class Recorder:
    def __init__(self, folder: Path):
        self.folder = folder
        self.channels: list[str] = []
        self.thread = None
        self.stop = threading.Event()
        self.state = {"connected": False, "error": "", "count": 0, "last": 0.0}

    def status(self) -> dict:
        return {**self.state, "channels": self.channels, "running": bool(self.thread and self.thread.is_alive())}

    def set_channels(self, channels: list[str]):
        channels = sorted({c.strip().lower().lstrip("#@") for c in channels if c and c.strip()})
        if channels == self.channels and self.thread and self.thread.is_alive():
            return
        self.shutdown()
        self.channels = channels
        if channels:
            self.stop = threading.Event()
            self.thread = threading.Thread(target=self._run, args=(self.stop, channels), daemon=True)
            self.thread.start()

    def shutdown(self):
        self.stop.set()
        ws = getattr(self, "ws", None)
        if ws:
            try:
                ws.close()
            except Exception:
                pass
        self.state["connected"] = False

    def _write(self, channel: str, msg: dict):
        day = datetime.fromtimestamp(msg["t"], timezone.utc).strftime("%Y-%m-%d")
        d = self.folder / channel
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{day}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.state["count"] += 1
        self.state["last"] = msg["t"]

    def _run(self, stop: threading.Event, channels: list[str]):
        import websocket
        delay = 2
        while not stop.is_set():
            try:
                ws = websocket.create_connection(URL, timeout=30, sslopt=_sslopt())
                self.ws = ws
                ws.send("CAP REQ :twitch.tv/tags")
                ws.send("PASS SCHMOOPIIE")
                ws.send(f"NICK justinfan{random.randint(10000, 99999)}")
                for ch in channels:
                    ws.send(f"JOIN #{ch}")
                self.state.update({"connected": True, "error": ""})
                delay = 2
                ws.settimeout(360)  # сервер шлёт PING раз в ~5 минут
                while not stop.is_set():
                    data = ws.recv()
                    if not data:
                        raise ConnectionError("соединение закрыто")
                    for line in data.split("\r\n"):
                        if not line:
                            continue
                        if line.startswith("PING"):
                            ws.send("PONG" + line[4:])
                            continue
                        if " RECONNECT" in line:
                            raise ConnectionError("сервер попросил переподключиться")
                        parsed = _parse(line)
                        if parsed:
                            self._write(*parsed)
            except Exception as e:
                if stop.is_set():
                    break
                self.state.update({"connected": False, "error": str(e)[:200]})
                stop.wait(delay)
                delay = min(60, delay * 2)
            finally:
                try:
                    self.ws.close()
                except Exception:
                    pass
        self.state["connected"] = False


def messages(folder: Path, channel: str, t0: float, t1: float) -> list[dict]:
    """Сообщения канала между unix-временами t0 и t1."""
    out = []
    d = folder / channel.lower()
    if not d.exists():
        return out
    day = datetime.fromtimestamp(t0, timezone.utc).date()
    end = datetime.fromtimestamp(t1, timezone.utc).date()
    while day <= end:
        f = d / f"{day:%Y-%m-%d}.jsonl"
        if f.exists():
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if t0 <= m["t"] <= t1:
                    out.append(m)
        day = day.fromordinal(day.toordinal() + 1)
    return out


def activity(msgs: list[dict], t0: float, seconds: int) -> list[int]:
    """Сообщений в каждую секунду записи стрима (0 — начало записи)."""
    out = [0] * max(0, int(seconds))
    for m in msgs:
        i = int(m["t"] - t0)
        if 0 <= i < len(out):
            out[i] += 1
    return out

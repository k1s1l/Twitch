"""Текстовый ИИ через Groq (тот же бесплатный ключ, что и для субтитров)."""
import json
import re
import time
from functools import lru_cache

import requests

from .subtitles import retry_delay

BASE = "https://api.groq.com/openai/v1"
# от лучшего к запасным: модели у Groq меняются, берём первую доступную
PREFERRED = [
    "openai/gpt-oss-120b",
    "moonshotai/kimi-k2-instruct",
    "llama-3.3-70b-versatile",
    "qwen/qwen3-32b",
    "openai/gpt-oss-20b",
    "llama-3.1-8b-instant",
]


@lru_cache(maxsize=4)
def pick_model(api_key: str) -> str:
    try:
        r = requests.get(f"{BASE}/models", headers={"Authorization": f"Bearer {api_key}"}, timeout=20)
        r.raise_for_status()
        ids = [m["id"] for m in r.json().get("data", []) if m.get("active", True)]
    except Exception:
        return PREFERRED[0]
    for m in PREFERRED:
        if m in ids:
            return m
    chat = [i for i in ids if not re.search(r"whisper|tts|guard|embed|audio", i)]
    return chat[0] if chat else PREFERRED[0]


def chat(api_key: str, prompt: str, temperature: float = 0.4) -> str:
    model = pick_model(api_key)
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": 4000,
        "response_format": {"type": "json_object"},
    }
    for attempt in range(6):
        r = requests.post(f"{BASE}/chat/completions", headers={"Authorization": f"Bearer {api_key}"},
                          json=body, timeout=180)
        if r.status_code != 429:
            break
        time.sleep(retry_delay(r, attempt))  # бесплатный лимит Groq: ждём и пробуем снова
    if r.status_code == 400 and "response_format" in r.text:  # модель без JSON-режима
        body.pop("response_format")
        r = requests.post(f"{BASE}/chat/completions", headers={"Authorization": f"Bearer {api_key}"},
                          json=body, timeout=180)
    if r.status_code != 200:
        raise RuntimeError(f"Groq ({model}) вернул {r.status_code}: {r.text[:300]}")
    return r.json()["choices"][0]["message"]["content"]


def parse_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if not m:
            raise
        return json.loads(m.group(0))

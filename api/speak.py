"""
Vercel function: POST /api/speak  ->  one MP3 made with the free Microsoft neural voices.

The web page splits long text into parts and calls this once per part, so each call
stays small and fast (well inside Vercel's time and size limits). There is no word
limit overall because the browser joins all the parts.

Body (JSON): {"text": "...", "voice": "bn-BD-NabanitaNeural", "rate": "+0%", "pitch": "+0Hz", "volume": "+0%"}
Optional:    set ACCESS_PASSWORD in Vercel -> requests must send header X-Access-Password.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from http.server import BaseHTTPRequestHandler

import edge_tts

MAX_CHARS = 3000                      # the page sends ~1,800 per part
VOICE_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2,4}(-[A-Za-z]+)?-[A-Za-z]+Neural$")
RATE_RE = re.compile(r"^[+-]\d{1,3}%$")          # rate and volume, e.g. "+10%"
PITCH_RE = re.compile(r"^[+-]\d{1,3}Hz$")        # e.g. "-6Hz"


async def _synth(text: str, voice: str, rate: str, pitch: str, volume: str) -> bytes:
    com = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, volume=volume)
    buf = bytearray()
    async for part in com.stream():
        if part["type"] == "audio":
            buf.extend(part["data"])
    return bytes(buf)


def synth(text: str, voice: str, rate: str, pitch: str = "+0Hz", volume: str = "+0%") -> bytes:
    last = None
    for _ in range(2):                # one quick retry for network hiccups
        try:
            audio = asyncio.run(_synth(text, voice, rate, pitch, volume))
            if audio:
                return audio
            last = RuntimeError("Microsoft returned no audio")
        except Exception as e:        # noqa: BLE001
            last = e
    raise last


class handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # lets the GitHub Pages copy of the site use this server too
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Access-Password")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, msg: str) -> None:
        self._send(code, json.dumps({"error": msg}).encode())

    def do_OPTIONS(self):
        self._send(204, b"")

    def do_GET(self):
        self._send(200, json.dumps({"ok": True, "password": bool(os.environ.get("ACCESS_PASSWORD"))}).encode())

    def do_POST(self):
        pw = os.environ.get("ACCESS_PASSWORD", "")
        if pw and self.headers.get("X-Access-Password", "") != pw:
            return self._error(401, "Wrong or missing access password. Add it in Settings.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 64_000:
                return self._error(413, "Part too large.")
            data = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._error(400, "Bad request body.")

        text = str(data.get("text", "")).strip()
        voice = str(data.get("voice", "bn-BD-NabanitaNeural"))
        rate = str(data.get("rate", "+0%"))
        pitch = str(data.get("pitch", "+0Hz"))
        volume = str(data.get("volume", "+0%"))
        if not text:
            return self._error(400, "No text.")
        if len(text) > MAX_CHARS:
            return self._error(413, f"Part longer than {MAX_CHARS} characters.")
        if not VOICE_RE.match(voice):
            return self._error(400, "Unknown voice.")
        if not RATE_RE.match(rate):
            rate = "+0%"
        if not PITCH_RE.match(pitch):
            pitch = "+0Hz"
        if not RATE_RE.match(volume):
            volume = "+0%"

        try:
            audio = synth(text, voice, rate, pitch, volume)
        except Exception as e:        # noqa: BLE001
            return self._error(502, f"Microsoft voice service failed: {e}")
        self._send(200, audio, "audio/mpeg")

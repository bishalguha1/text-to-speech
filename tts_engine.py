"""
tts_engine.py - turns any amount of Bengali / English text into one MP3.

How it works
1. clean_text()   - tidy the pasted text (keeps Bengali ZWJ/ZWNJ intact)
2. split_text()   - cut it into sentences, mark each one Bengali or English,
                    then pack sentences into chunks small enough for the API
3. a Provider     - turns one chunk into MP3 bytes
                    * TokenHarborSpeech : POST /v1/audio/speech (OpenAI style)
                    * TokenHarborChat   : POST /v1/chat/completions with audio output
                    * EdgeTTS           : free Microsoft neural voices (no key)
4. merge_mp3()    - joins every chunk, in order, into one file
                    (ffmpeg if it is installed, otherwise a safe byte join)

There is no word limit: long text simply becomes more chunks.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests

# ----------------------------------------------------------------------------
# Voices
# ----------------------------------------------------------------------------

EDGE_VOICES = {
    "bn": [
        ("bn-BD-NabanitaNeural", "Nabanita - Bangladesh, female"),
        ("bn-BD-PradeepNeural", "Pradeep - Bangladesh, male"),
        ("bn-IN-TanishaaNeural", "Tanishaa - India, female"),
        ("bn-IN-BashkarNeural", "Bashkar - India, male"),
    ],
    "en": [
        ("en-GB-RyanNeural", "Ryan - UK, male"),
        ("en-GB-SoniaNeural", "Sonia - UK, female"),
        ("en-US-GuyNeural", "Guy - US, male"),
        ("en-US-AriaNeural", "Aria - US, female"),
        ("en-US-JennyNeural", "Jenny - US, female"),
        ("en-US-AndrewNeural", "Andrew - US, male"),
        ("en-IN-PrabhatNeural", "Prabhat - India, male"),
        ("en-IN-NeerjaNeural", "Neerja - India, female"),
    ],
}

# OpenAI-style voice names (what most /v1/audio/speech gateways accept)
OPENAI_VOICES = [
    "alloy", "ash", "ballad", "coral", "echo", "fable", "nova",
    "onyx", "sage", "shimmer", "verse", "marin", "cedar",
]

LANG_INSTRUCTIONS = {
    "bn": ("Read this aloud in natural, clear standard Bengali (Bangla) with correct "
           "Bengali pronunciation. Keep English names and words in English pronunciation."),
    "en": "Read this aloud in clear, natural English.",
}

# ----------------------------------------------------------------------------
# 1. Cleaning
# ----------------------------------------------------------------------------

_BN = re.compile(r"[ঀ-৿]")
_LATIN = re.compile(r"[A-Za-z]")


def clean_text(text: str, strip_markdown: bool = True) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # drop invisible junk but KEEP U+200C / U+200D (needed for Bengali conjuncts)
    text = re.sub(r"[​⁠﻿­]", "", text)
    if strip_markdown:
        text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)      # headings
        text = re.sub(r"^\s*>\s?", "", text, flags=re.M)               # quotes
        text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.M)           # bullets
        text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)           # links
        text = re.sub(r"(\*\*|__|\*|`)", "", text)                     # bold/italic/code
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def detect_lang(s: str) -> str:
    bn = len(_BN.findall(s))
    la = len(_LATIN.findall(s))
    if bn == 0 and la == 0:
        return ""          # numbers / punctuation only -> join the neighbour
    # English names inside a Bengali line are normal, so lean Bengali
    return "bn" if bn >= 0.25 * la else "en"


# ----------------------------------------------------------------------------
# 2. Splitting
# ----------------------------------------------------------------------------

_SENT_END = re.compile(r"(?<=[.!?।॥])\s+|\n+")


def _hard_split(s: str, max_chars: int) -> list[str]:
    """A 'sentence' with no punctuation that is still too long: cut at commas, then spaces."""
    out, cur = [], ""
    for piece in re.split(r"(?<=[,;:,])\s+|\s+", s):
        if not piece:
            continue
        if len(cur) + len(piece) + 1 > max_chars and cur:
            out.append(cur)
            cur = piece
        else:
            cur = f"{cur} {piece}".strip()
        while len(cur) > max_chars:            # a single giant token
            out.append(cur[:max_chars])
            cur = cur[max_chars:]
    if cur:
        out.append(cur)
    return out


@dataclass
class Chunk:
    index: int
    text: str
    lang: str   # "bn" or "en"


def split_text(text: str, max_chars: int, lang_mode: str = "auto") -> list[Chunk]:
    """lang_mode: 'auto' (switch voice per sentence), 'bn' or 'en' (one voice)."""
    sentences: list[tuple[str, str]] = []
    for raw in _SENT_END.split(text):
        raw = raw.strip()
        if not raw:
            continue
        lang = lang_mode if lang_mode in ("bn", "en") else detect_lang(raw)
        for part in ([raw] if len(raw) <= max_chars else _hard_split(raw, max_chars)):
            sentences.append((part, lang))

    # sentences with no letters take the language of the previous sentence
    last = "bn"
    fixed = []
    for s, lang in sentences:
        lang = lang or last
        last = lang
        fixed.append((s, lang))
    # leading letterless sentences: take the first real language
    first_real = next((l for _, l in fixed if l), "bn")
    fixed = [(s, l or first_real) for s, l in fixed]

    chunks: list[Chunk] = []
    cur, cur_lang = "", None
    for s, lang in fixed:
        if cur and (lang != cur_lang or len(cur) + len(s) + 1 > max_chars):
            chunks.append(Chunk(len(chunks), cur, cur_lang))
            cur = ""
        cur_lang = lang
        cur = f"{cur} {s}".strip() if cur else s
    if cur:
        chunks.append(Chunk(len(chunks), cur, cur_lang))
    return chunks


# ----------------------------------------------------------------------------
# 3. Providers
# ----------------------------------------------------------------------------

class TTSError(Exception):
    pass


def _api_error(r: requests.Response) -> str:
    try:
        j = r.json()
        msg = j.get("error", j)
        if isinstance(msg, dict):
            msg = msg.get("message") or msg
        return f"HTTP {r.status_code}: {msg}"
    except Exception:
        return f"HTTP {r.status_code}: {r.text[:300]}"


class TokenHarborSpeech:
    """OpenAI-compatible POST {base}/audio/speech -> raw MP3 bytes."""
    name = "tokenharbor_speech"
    max_chars = 3800          # OpenAI limit is 4096 characters per request
    workers = 3

    def __init__(self, api_key, base_url, model, voice, speed=1.0, style=""):
        if not api_key:
            raise TTSError("No Token Harbor API key. Add it in Settings.")
        self.key, self.base = api_key, base_url.rstrip("/")
        self.model, self.voice, self.speed, self.style = model, voice, speed, style

    def synth(self, chunk: Chunk) -> bytes:
        body = {"model": self.model, "input": chunk.text, "voice": self.voice,
                "response_format": "mp3"}
        instr = " ".join(x for x in (LANG_INSTRUCTIONS.get(chunk.lang, ""), self.style) if x)
        if instr and "tts-1" not in self.model:   # tts-1 / tts-1-hd ignore instructions
            body["instructions"] = instr
        if abs(self.speed - 1.0) > 0.01:
            body["speed"] = self.speed
        r = requests.post(f"{self.base}/audio/speech", json=body, timeout=180,
                          headers={"Authorization": f"Bearer {self.key}"})
        ctype = r.headers.get("content-type", "")
        if r.status_code != 200 or "json" in ctype or "text/html" in ctype:
            raise TTSError(_api_error(r))
        if len(r.content) < 200:
            raise TTSError("The API returned an empty audio file.")
        return r.content


class TokenHarborChat:
    """Audio-output chat model: POST {base}/chat/completions with modalities [text, audio]."""
    name = "tokenharbor_chat"
    max_chars = 3000
    workers = 3

    def __init__(self, api_key, base_url, model, voice, speed=1.0, style=""):
        if not api_key:
            raise TTSError("No Token Harbor API key. Add it in Settings.")
        self.key, self.base = api_key, base_url.rstrip("/")
        self.model, self.voice, self.speed, self.style = model, voice, speed, style

    def synth(self, chunk: Chunk) -> bytes:
        system = ("You are a text-to-speech reader. Read the user's text aloud exactly as "
                  "written, word for word, in its own language. Do not translate, summarise, "
                  "add, skip or comment on anything. " + LANG_INSTRUCTIONS.get(chunk.lang, ""))
        if abs(self.speed - 1.0) > 0.01:
            system += f" Speak at about {self.speed:.2f}x normal speed."
        if self.style:
            system += " Style: " + self.style
        body = {"model": self.model, "modalities": ["text", "audio"],
                "audio": {"voice": self.voice, "format": "mp3"},
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": chunk.text}]}
        r = requests.post(f"{self.base}/chat/completions", json=body, timeout=240,
                          headers={"Authorization": f"Bearer {self.key}"})
        if r.status_code != 200:
            raise TTSError(_api_error(r))
        try:
            data = r.json()["choices"][0]["message"]["audio"]["data"]
        except Exception:
            raise TTSError("This model replied without audio. Pick an audio-capable model "
                           "(for example one with 'audio' in its name) or use the speech endpoint.")
        return base64.b64decode(data)


class EdgeTTS:
    """Free Microsoft neural voices through the edge-tts package. No key needed."""
    name = "edge"
    max_chars = 2500
    workers = 4

    def __init__(self, voice_bn, voice_en, speed=1.0, **_):
        self.voices = {"bn": voice_bn, "en": voice_en}
        pct = round((speed - 1.0) * 100)
        self.rate = f"{'+' if pct >= 0 else ''}{pct}%"

    def synth(self, chunk: Chunk) -> bytes:
        import edge_tts

        async def run():
            com = edge_tts.Communicate(chunk.text, self.voices[chunk.lang], rate=self.rate)
            buf = bytearray()
            async for part in com.stream():
                if part["type"] == "audio":
                    buf.extend(part["data"])
            return bytes(buf)

        audio = asyncio.run(run())
        if not audio:
            raise TTSError("edge-tts returned no audio (check the internet connection).")
        return audio


def make_provider(opts: dict, settings: dict):
    engine = opts.get("engine", "edge")
    speed = float(opts.get("speed", 1.0))
    if engine == "edge":
        return EdgeTTS(opts.get("voice_bn", "bn-BD-NabanitaNeural"),
                       opts.get("voice_en", "en-GB-RyanNeural"), speed)
    cls = TokenHarborSpeech if engine == "tokenharbor_speech" else TokenHarborChat
    default_model = (settings.get("TH_TTS_MODEL") if cls is TokenHarborSpeech
                     else settings.get("TH_AUDIO_CHAT_MODEL"))
    return cls(settings.get("TOKENHARBOR_API_KEY", ""),
               settings.get("TOKENHARBOR_BASE_URL", "https://tokenharbor.ai/v1"),
               (opts.get("model") or default_model or "").strip(),
               opts.get("voice", "nova"), speed, opts.get("style", "").strip())


# ----------------------------------------------------------------------------
# 4. Merging
# ----------------------------------------------------------------------------

def _strip_id3(b: bytes) -> bytes:
    if b[:3] == b"ID3" and len(b) > 10:
        size = (b[6] << 21) | (b[7] << 14) | (b[8] << 7) | b[9]
        return b[10 + size:]
    return b


def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def merge_mp3(parts: list[bytes], out_path: str) -> None:
    ff = find_ffmpeg()
    if ff and len(parts) > 1:
        with tempfile.TemporaryDirectory() as td:
            lst = os.path.join(td, "list.txt")
            with open(lst, "w", encoding="utf-8") as f:
                for i, p in enumerate(parts):
                    fp = os.path.join(td, f"{i:05d}.mp3")
                    with open(fp, "wb") as g:
                        g.write(p)
                    f.write(f"file '{fp}'\n")
            r = subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error",
                                "-f", "concat", "-safe", "0", "-i", lst,
                                "-c:a", "libmp3lame", "-b:a", "128k", out_path],
                               capture_output=True)
            if r.returncode == 0:
                return
    # no ffmpeg (or it failed): MP3 frames can simply be joined
    with open(out_path, "wb") as f:
        for i, p in enumerate(parts):
            f.write(p if i == 0 else _strip_id3(p))


# ----------------------------------------------------------------------------
# Whole job
# ----------------------------------------------------------------------------

def synthesize(text: str, opts: dict, settings: dict, out_path: str,
               progress=lambda done, total: None, cancelled=lambda: False) -> dict:
    provider = make_provider(opts, settings)
    text = clean_text(text, opts.get("strip_markdown", True))
    if not text:
        raise TTSError("There is no text to read.")
    chunks = split_text(text, provider.max_chars, opts.get("lang_mode", "auto"))
    total = len(chunks)
    results: list[bytes | None] = [None] * total
    done = 0
    progress(0, total)

    def work(ch: Chunk) -> bytes:
        last_err = None
        for attempt in range(4):
            if cancelled():
                raise TTSError("Cancelled.")
            try:
                return provider.synth(ch)
            except TTSError as e:
                last_err = e
                msg = str(e)
                # don't retry errors that will never fix themselves
                if any(c in msg for c in ("HTTP 400", "HTTP 401", "HTTP 403", "HTTP 404",
                                          "No Token Harbor", "without audio")):
                    break
            except Exception as e:     # network hiccup etc.
                last_err = e
            time.sleep([2, 5, 12, 0][attempt])
        raise TTSError(f"Part {ch.index + 1} of {total} failed: {last_err}")

    with ThreadPoolExecutor(max_workers=provider.workers) as ex:
        futures = {ex.submit(work, ch): ch.index for ch in chunks}
        try:
            for fut in futures:          # iterate in order; others keep running
                results[futures[fut]] = fut.result()
                done += 1
                progress(done, total)
        except Exception:
            for f in futures:
                f.cancel()
            raise

    merge_mp3(results, out_path)
    return {"chunks": total, "chars": len(text),
            "bn_chunks": sum(c.lang == "bn" for c in chunks),
            "en_chunks": sum(c.lang == "en" for c in chunks)}

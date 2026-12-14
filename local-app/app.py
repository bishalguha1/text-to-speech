"""
app.py - local website for Bengali / English text-to-speech.

Run:  start.bat   (or:  python app.py)
Open: http://127.0.0.1:5055
"""

from __future__ import annotations

import os
import sys
import traceback


def _log_crash(t, v, tb):
    # if the app ever stops with an error, it is written to app-error.log next to this file
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app-error.log"), "a",
              encoding="utf-8") as f:
        f.write("".join(traceback.format_exception(t, v, tb)) + "\n")
    sys.__excepthook__(t, v, tb)


sys.excepthook = _log_crash


class _Tee:
    """Shows output in the window AND saves it to run.log (so problems can be checked later)."""
    def __init__(self, stream, path):
        self.stream, self.f = stream, open(path, "a", encoding="utf-8", buffering=1)
    def write(self, s):
        try:
            if self.stream:
                self.stream.write(s)
        except Exception:
            pass
        self.f.write(s)
    def flush(self):
        try:
            if self.stream:
                self.stream.flush()
        except Exception:
            pass
        self.f.flush()


_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run.log")
sys.stdout = _Tee(sys.stdout, _LOG)
sys.stderr = _Tee(sys.stderr, _LOG)
print(f"--- starting, Python {sys.version.split()[0]} ---")
import threading
import time
import uuid
from datetime import datetime

import requests
from flask import Flask, abort, jsonify, request, send_from_directory

import tts_engine as eng

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE, "outputs")
ENV_PATH = os.path.join(BASE, ".env")
os.makedirs(OUT_DIR, exist_ok=True)

DEFAULTS = {
    "TOKENHARBOR_API_KEY": "",
    "TOKENHARBOR_BASE_URL": "https://tokenharbor.ai/v1",
    "TH_TTS_MODEL": "gpt-4o-mini-tts",
    "TH_AUDIO_CHAT_MODEL": "gpt-4o-audio-preview",
}

app = Flask(__name__, static_folder="static", static_url_path="/static")
JOBS: dict[str, dict] = {}


# ---------------------------------------------------------------- settings --

def load_settings() -> dict:
    s = dict(DEFAULTS)
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    s[k.strip()] = v.strip().strip('"').strip("'")
    for k in DEFAULTS:                      # real environment variables win
        if os.environ.get(k):
            s[k] = os.environ[k]
    return s


def save_settings(new: dict) -> None:
    s = load_settings()
    for k in DEFAULTS:
        if k in new and new[k] is not None:
            if k == "TOKENHARBOR_API_KEY" and not new[k].strip():
                continue                   # blank box = keep the saved key
            s[k] = new[k].strip()
    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.write("# Token Harbor settings for the text-to-speech app. Keep this file private.\n")
        for k in DEFAULTS:
            f.write(f"{k}={s.get(k, '')}\n")


def mask(key: str) -> str:
    return "" if not key else (key[:6] + "..." + key[-4:] if len(key) > 12 else "saved")


# ---------------------------------------------------------------- routes ----

@app.get("/")
def index():
    return send_from_directory(os.path.join(BASE, "static"), "index.html")


@app.get("/api/config")
def config():
    s = load_settings()
    return jsonify({
        "edge_voices": eng.EDGE_VOICES,
        "openai_voices": eng.OPENAI_VOICES,
        "has_key": bool(s["TOKENHARBOR_API_KEY"]),
        "key_masked": mask(s["TOKENHARBOR_API_KEY"]),
        "base_url": s["TOKENHARBOR_BASE_URL"],
        "tts_model": s["TH_TTS_MODEL"],
        "audio_chat_model": s["TH_AUDIO_CHAT_MODEL"],
        "ffmpeg": bool(eng.find_ffmpeg()),
    })


@app.post("/api/settings")
def settings():
    save_settings(request.get_json(force=True) or {})
    return config()


@app.post("/api/test-tokenharbor")
def test_tokenharbor():
    """Lists the models your key can use and tries a one-line speech request."""
    s = load_settings()
    key, base = s["TOKENHARBOR_API_KEY"], s["TOKENHARBOR_BASE_URL"].rstrip("/")
    if not key:
        return jsonify({"ok": False, "message": "Save your API key first."})
    out = {"ok": False, "models": [], "audio_models": [], "speech_test": None, "chat_test": None}
    try:
        r = requests.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
        if r.status_code != 200:
            out["message"] = "Could not list models: " + eng._api_error(r)
            return jsonify(out)
        ids = sorted(m.get("id", "") for m in r.json().get("data", []))
        out["models"] = ids
        out["audio_models"] = [m for m in ids if any(w in m.lower() for w in
                               ("tts", "audio", "speech", "voice", "sonic", "eleven"))]
    except Exception as e:
        out["message"] = f"Could not reach Token Harbor: {e}"
        return jsonify(out)

    sample = eng.Chunk(0, "আমি বাংলায় কথা বলছি। This is a short test.", "bn")
    for label, cls, model in (("speech_test", eng.TokenHarborSpeech, s["TH_TTS_MODEL"]),
                              ("chat_test", eng.TokenHarborChat, s["TH_AUDIO_CHAT_MODEL"])):
        try:
            audio = cls(key, base, model, "nova").synth(sample)
            name = f"_test_{label}.mp3"
            with open(os.path.join(OUT_DIR, name), "wb") as f:
                f.write(audio)
            out[label] = {"ok": True, "model": model, "file": f"/outputs/{name}"}
        except Exception as e:
            out[label] = {"ok": False, "model": model, "error": str(e)}
    out["ok"] = True
    return jsonify(out)


@app.post("/api/jobs")
def start_job():
    data = request.get_json(force=True) or {}
    text = data.get("text", "")
    if not text.strip():
        return jsonify({"error": "Paste some text first."}), 400

    job_id = uuid.uuid4().hex[:10]
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    fname = f"tts_{stamp}_{data.get('engine', 'edge')}.mp3"
    job = {"id": job_id, "status": "running", "done": 0, "total": 0, "error": None,
           "file": None, "started": time.time(), "cancel": False, "info": None}
    JOBS[job_id] = job

    def run():
        try:
            def prog(d, t):
                job["done"], job["total"] = d, t
            info = eng.synthesize(text, data, load_settings(), os.path.join(OUT_DIR, fname),
                                  progress=prog, cancelled=lambda: job["cancel"])
            with open(os.path.join(OUT_DIR, fname[:-4] + ".txt"), "w", encoding="utf-8") as f:
                f.write(text)
            job.update(status="done", file=f"/outputs/{fname}", info=info)
        except Exception as e:
            job.update(status="error", error=str(e))
        job["seconds"] = round(time.time() - job["started"], 1)

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"id": job_id})


@app.get("/api/jobs/<job_id>")
def job_status(job_id):
    job = JOBS.get(job_id) or abort(404)
    return jsonify({k: v for k, v in job.items() if k != "cancel"})


@app.post("/api/jobs/<job_id>/cancel")
def job_cancel(job_id):
    job = JOBS.get(job_id) or abort(404)
    job["cancel"] = True
    return jsonify({"ok": True})


@app.get("/api/history")
def history():
    files = [f for f in os.listdir(OUT_DIR) if f.endswith(".mp3") and not f.startswith("_test")]
    files.sort(reverse=True)
    items = []
    for f in files[:40]:
        txt = os.path.join(OUT_DIR, f[:-4] + ".txt")
        preview = ""
        if os.path.exists(txt):
            with open(txt, encoding="utf-8") as g:
                preview = g.read(140).replace("\n", " ")
        items.append({"name": f, "url": f"/outputs/{f}", "preview": preview,
                      "kb": round(os.path.getsize(os.path.join(OUT_DIR, f)) / 1024)})
    return jsonify(items)


@app.get("/outputs/<path:name>")
def outputs(name):
    return send_from_directory(OUT_DIR, name, as_attachment=request.args.get("dl") == "1")


if __name__ == "__main__":
    import webbrowser
    print("\n  Text-to-speech is running:  http://127.0.0.1:5055\n  Close this window to stop it.\n")
    if os.environ.get("TTS_NO_BROWSER") != "1":
        threading.Timer(1.5, lambda: webbrowser.open("http://127.0.0.1:5055")).start()
    app.run(host="127.0.0.1", port=5055, debug=False, threaded=True)

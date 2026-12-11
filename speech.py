"""Deepgram helpers shared by the server and the listener: the API key, text to speech (opt-in) and speech to text.

The key comes from DEEPGRAM_API_KEY or the .env next to this file (gitignored, written by setup.py). It is never printed.
"""
import io
import json
import os
import queue
import threading
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
VOICE = os.environ.get("TEACH_VOICE", "aura-2-thalia-en")
TTS_RATE = 24000


def _env_value(name: str) -> str | None:
    v = os.environ.get(name)
    if v:
        return v
    env = HERE / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip("\"'") or None
    return None


def api_key() -> str | None:
    return _env_value("DEEPGRAM_API_KEY")


def enabled() -> bool:
    """Speech output is off unless the student asked for it."""
    return (_env_value("TEACH_SPEAK") or "0").strip() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------- speech to text
def transcribe(pcm_wav: bytes, keyterms: list[str] | None = None) -> str:
    terms = "".join("&keyterm=" + urllib.parse.quote(t) for t in (keyterms or []))
    req = urllib.request.Request(
        "https://api.deepgram.com/v1/listen?model=nova-3&smart_format=true&language=en" + terms,
        data=pcm_wav, headers={"Authorization": f"Token {api_key()}", "Content-Type": "audio/wav"})
    try:
        r = json.load(urllib.request.urlopen(req, timeout=30))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Deepgram speech-to-text failed ({e.code})")
    return r["results"]["channels"][0]["alternatives"][0]["transcript"].strip()


def wav_bytes(pcm, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


# ---------------------------------------------------------------- text to speech
_q: "queue.Queue[str]" = queue.Queue()
_gen = {"n": 0, "playing": False}
_started = {"v": False}


def _synth(text: str) -> bytes:
    req = urllib.request.Request(
        f"https://api.deepgram.com/v1/speak?model={VOICE}&encoding=linear16&sample_rate={TTS_RATE}&container=none",
        data=json.dumps({"text": text}).encode(), headers={"Authorization": f"Token {api_key()}", "Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=30).read()


def _worker():
    import numpy as np
    import sounddevice as sd
    while True:
        text = _q.get()
        gen = _gen["n"]
        try:
            pcm = np.frombuffer(_synth(text), dtype=np.int16)
            if gen != _gen["n"]:
                continue
            _gen["playing"] = True
            sd.play(pcm, TTS_RATE)
            sd.wait()
        except Exception:
            pass
        finally:
            _gen["playing"] = False


def say(text: str):
    if not _started["v"]:
        _started["v"] = True
        threading.Thread(target=_worker, daemon=True).start()
    _q.put(text[:900])


def busy() -> bool:
    return _gen["playing"] or not _q.empty()


def stop():
    """Cut speech off now (you started talking, or asked it to stop)."""
    _gen["n"] += 1
    while not _q.empty():
        try:
            _q.get_nowait()
        except queue.Empty:
            break
    try:
        import sounddevice as sd
        sd.stop()
    except Exception:
        pass
    _gen["playing"] = False

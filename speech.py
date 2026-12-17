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
        r = json.load(urllib.request.urlopen(req, timeout=20))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Deepgram speech-to-text failed ({e.code})")
    return r["results"]["channels"][0]["alternatives"][0]["transcript"].strip()


class _Live:
    """One background event loop for streaming speech to text (started on first use)."""
    loop = None
    session = None

    @classmethod
    def get(cls):
        if cls.loop is None:
            import asyncio
            cls.loop = asyncio.new_event_loop()
            threading.Thread(target=cls.loop.run_forever, daemon=True).start()
        return cls.loop


class Utterance:
    """Streams audio to Deepgram WHILE the student talks, so letting go of the key only waits for the last words (about 0.3 s)
    instead of uploading and transcribing the whole clip (1.5 s or more). feed() raw int16 PCM from any thread; finish() returns the text."""

    def __init__(self, rate: int = 16000, keyterms: list[str] | None = None):
        import asyncio
        self.loop = _Live.get()
        self.q: "asyncio.Queue[bytes | None]" = asyncio.Queue()
        terms = "".join("&keyterm=" + urllib.parse.quote(t) for t in (keyterms or []))
        url = (f"wss://api.deepgram.com/v1/listen?model=nova-3&smart_format=true&language=en&encoding=linear16&channels=1"
               f"&sample_rate={rate}&interim_results=false" + terms)
        self.fut = asyncio.run_coroutine_threadsafe(self._run(url), self.loop)
        self.closed = False

    async def _run(self, url: str) -> str:
        import asyncio
        import aiohttp
        if _Live.session is None:
            _Live.session = aiohttp.ClientSession()
        texts: list[str] = []
        async with _Live.session.ws_connect(url, headers={"Authorization": f"Token {api_key()}"}, timeout=aiohttp.ClientWSTimeout(ws_receive=None, ws_close=5)) as ws:
            async def read():
                async for m in ws:
                    if m.type != aiohttp.WSMsgType.TEXT:
                        break
                    d = json.loads(m.data)
                    if d.get("type") == "Results" and d.get("is_final"):
                        t = d["channel"]["alternatives"][0]["transcript"].strip()
                        if t:
                            texts.append(t)
            reader = asyncio.create_task(read())
            while (b := await self.q.get()) is not None:
                await ws.send_bytes(b)
            await ws.send_str('{"type": "CloseStream"}')     # Deepgram flushes the last words, sends them, then closes
            await asyncio.wait_for(reader, 6)
        return " ".join(texts).strip()

    def feed(self, pcm_bytes: bytes):
        if not self.closed:
            self.loop.call_soon_threadsafe(self.q.put_nowait, pcm_bytes)

    def finish(self, timeout: float = 8.0) -> str:
        """The text of everything fed. Raises if streaming failed (the caller falls back to transcribe())."""
        if not self.closed:
            self.closed = True
            self.loop.call_soon_threadsafe(self.q.put_nowait, None)
        return self.fut.result(timeout)

    def cancel(self):
        self.closed = True
        self.fut.cancel()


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

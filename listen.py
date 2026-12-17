"""Push-to-talk listener for jarvis-learn.

Hold the talk key, speak, let go. Deepgram transcribes it and one line is printed:

    HEARD: <what you said>

Claude Code's Monitor tool turns each printed line into a message for the session, which is how you talk to the teacher.
Other lines: READY, MODE, ERROR.

    python listen.py              # run
    python listen.py --selftest   # record 1.5 s and report the level (no Deepgram key needed)

Environment: TEACH_PTT (macOS default alt_r = right Option, elsewhere f9; a chord like cmd+alt+z works), TEACH_TOGGLE (f10: hands-free on/off),
             TEACH_STOP (f8: cut speech off), TEACH_PORT (8780).
"""
import collections
import json
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np
import sounddevice as sd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import speech  # noqa: E402

RATE = 16000
PORT = int(os.environ.get("TEACH_PORT", "8780"))
PTT = os.environ.get("TEACH_PTT", "alt_r" if sys.platform == "darwin" else "f9").lower()
TOGGLE = os.environ.get("TEACH_TOGGLE", "f10").lower()
STOP = os.environ.get("TEACH_STOP", "f8").lower()
TAIL = float(os.environ.get("TEACH_TAIL", "0.3"))
SILENCE = float(os.environ.get("TEACH_SILENCE", "1.3"))
SPEECH_RMS = float(os.environ.get("TEACH_SPEECH_RMS", "350"))
KEYTERMS = ["fraction", "denominator", "numerator", "thermodynamics", "entropy", "congruent", "canvas", "photosynthesis", "derivative",
            "integral", "eigenvalue", "mitochondria"] + [t.strip() for t in os.environ.get("TEACH_KEYTERMS", "").split(",") if t.strip()]


def out(line: str):
    print(line, flush=True)


def post(path: str, body: dict | None = None, timeout: float = 2.0) -> dict:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=json.dumps(body or {}).encode(), headers={"Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req, timeout=timeout))
    except Exception:
        return {}


def notify(event: str, text: str = ""):
    threading.Thread(target=post, args=("/api/mic", {"event": event, "text": text}), daemon=True).start()


def speaking() -> bool:
    try:
        return bool(json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/state", timeout=1.0)).get("speaking"))
    except Exception:
        return False


class Recorder:
    """The mic stays open; audio is kept only while recording (plus a little pre-roll so the first syllable survives)."""

    def __init__(self):
        self.recording = False
        self.heard_speech = False
        self.last_loud = 0.0
        self.frames: list[np.ndarray] = []
        self.preroll = collections.deque(maxlen=5)
        self.stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=1600, callback=self._cb)
        self.stream.start()

    live: "speech.Utterance | None" = None

    def _cb(self, data, frames, t, status):
        block = data[:, 0].copy()
        if self.recording:
            self.frames.append(block)
            live = self.live
            if live:
                live.feed(block.tobytes())
            if float(np.sqrt(np.mean(block.astype(np.float64) ** 2))) > SPEECH_RMS:
                self.last_loud = time.monotonic()
                self.heard_speech = True
        else:
            self.preroll.append(block)

    def start(self, stream: bool = True):
        self.stop()
        self.frames = list(self.preroll)
        try:                                          # start streaming now, so the words are mostly transcribed by the time the key comes up
            if not stream:
                raise RuntimeError("batch")
            live = speech.Utterance(RATE, KEYTERMS)
            for b in self.frames:
                live.feed(b.tobytes())
            self.live = live
        except Exception:
            self.live = None
        self.last_loud = time.monotonic()
        self.heard_speech = False
        self.recording = True

    def stop(self) -> np.ndarray:
        """Stop and throw the stream away (the audio is returned)."""
        pcm, live = self.take()
        if live:
            live.cancel()
        return pcm

    def take(self) -> "tuple[np.ndarray, speech.Utterance | None]":
        """Stop and keep both: the audio, and the stream that has been transcribing it."""
        self.recording = False
        live, self.live = self.live, None
        return (np.concatenate(self.frames) if self.frames else np.zeros(0, dtype=np.int16)), live


def handle(pcm: np.ndarray, live: "speech.Utterance | None" = None):
    if len(pcm) / RATE < 0.35:
        if live:
            live.cancel()
        notify("idle")
        return
    try:
        text = None
        if live:
            try:
                text = live.finish()
            except Exception:
                text = None                           # streaming failed: fall back to sending the whole clip
        if text is None:
            text = speech.transcribe(speech.wav_bytes(pcm, RATE), KEYTERMS)
    except Exception as e:
        out(f"ERROR: {e}")
        notify("idle")
        return
    if not text:
        notify("idle")
        return
    notify("heard", text)
    out(f"HEARD: {text}")


def selftest():
    rec = Recorder()
    rec.start(stream=False)
    time.sleep(1.5)
    pcm = rec.stop()
    rms = float(np.sqrt(np.mean(pcm.astype(np.float64) ** 2))) if len(pcm) else 0.0
    out(f"selftest: {len(pcm) / RATE:.2f}s captured, rms={rms:.0f}, peak={int(np.abs(pcm).max()) if len(pcm) else 0}")
    out(f"input device: {sd.query_devices(kind='input')['name']}")


def watch_answers():
    """Answers given on the canvas (buttons, the text box) become ANSWERED lines, the same way spoken ones become HEARD lines."""
    seen = 0
    while True:
        time.sleep(0.6)
        try:
            r = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/answers?after={seen}", timeout=2))
        except Exception:
            continue
        for a in r.get("answers", []):
            seen = max(seen, a["n"])
            out(f"ANSWERED: {a['value']}")


def main():
    if "--selftest" in sys.argv:
        return selftest()
    from pynput import keyboard
    if not speech.api_key():
        out("ERROR: no Deepgram key. Run setup.py (or put DEEPGRAM_API_KEY=... in .env) and restart the listener.")
        sys.exit(2)

    mods = {"cmd": ("cmd", "cmd_l", "cmd_r"), "alt": ("alt", "alt_l", "alt_r", "alt_gr"), "ctrl": ("ctrl", "ctrl_l", "ctrl_r"),
            "shift": ("shift", "shift_l", "shift_r")}
    parts = PTT.split("+")
    need = [{getattr(keyboard.Key, n) for n in mods[m] if hasattr(keyboard.Key, n)} for m in parts[:-1]]
    name = parts[-1]
    main_key = getattr(keyboard.Key, name, None) or keyboard.KeyCode.from_char(name)
    tkey = getattr(keyboard.Key, TOGGLE, None) or keyboard.KeyCode.from_char(TOGGLE)
    skey = getattr(keyboard.Key, STOP, None) or keyboard.KeyCode.from_char(STOP)
    held: set = set()
    rec = Recorder()
    st = {"down": False, "gen": 0, "ptt": False}
    conv = threading.Event()

    def chord_ok():
        return all(held & g for g in need)

    def converse():
        while conv.is_set():
            time.sleep(0.05)
            if st["ptt"] or speaking():
                continue
            if not rec.recording:
                rec.start(stream=False)               # hands-free waits through silence: don't stream (and pay for) it
                notify("down")
            elif rec.heard_speech and time.monotonic() - rec.last_loud > SILENCE:
                pcm = rec.stop()
                notify("up")
                handle(pcm)
            elif not rec.heard_speech and time.monotonic() - rec.last_loud > 30:
                rec.stop()
                notify("idle")
        if rec.recording and not st["ptt"]:
            rec.stop()
            notify("idle")

    def on_press(k):
        if isinstance(k, keyboard.Key):
            held.add(k)
        if k == tkey:
            if conv.is_set():
                conv.clear()
                out("MODE: hands-free off")
            else:
                conv.set()
                out("MODE: hands-free on")
                threading.Thread(target=converse, daemon=True).start()
        elif k == skey:
            threading.Thread(target=post, args=("/api/stop",), daemon=True).start()
        elif k == main_key and chord_ok() and not st["down"]:
            st["down"] = True
            st["gen"] += 1
            st["ptt"] = True
            rec.stop()
            rec.start()
            notify("down")

    def on_release(k):
        held.discard(k)
        if st["down"] and (k == main_key or not chord_ok()):
            st["down"] = False
            gen = st["gen"]
            notify("up")

            def finish():
                time.sleep(TAIL)                      # people let go of the key a little early
                if st["gen"] != gen:
                    return
                st["ptt"] = False
                handle(*rec.take())
            threading.Thread(target=finish, daemon=True).start()

    threading.Thread(target=watch_answers, daemon=True).start()
    out(f"READY: hold {PTT.upper()} to talk, {TOGGLE.upper()} for hands-free, {STOP.upper()} stops speech (mic: {sd.query_devices(kind='input')['name']})")
    with keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
        listener.join()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""One-shot setup for jarvis-learn. Safe to run again. Standard library only, so it works before anything is installed.

    python3 setup.py                     # set up everything; if no Deepgram key is known, exit 3 after printing NEED_DEEPGRAM_KEY
    python3 setup.py --key-stdin         # read the Deepgram key from standard input (keeps it out of shell history and process lists)
    python3 setup.py --speak             # also let the teacher talk out loud (default: canvas only)
    python3 setup.py --check             # report what is and is not set up, change nothing

What it does: makes .venv, installs requirements.txt, stores the Deepgram key in .env (mode 600, never printed),
checks the key with Deepgram, writes .mcp.json so Claude Code can start the teacher, and tests the microphone.
Exit codes: 0 done, 3 a Deepgram key is needed, 4 the key was rejected, 1 something else failed.
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
WIN = os.name == "nt"
VENV = HERE / ".venv"
PY = VENV / ("Scripts/python.exe" if WIN else "bin/python")
ENV = HERE / ".env"
MCP = HERE / ".mcp.json"


def say(msg: str):
    print(msg, flush=True)


def read_env() -> dict:
    out = {}
    if ENV.exists():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip("\"'")
    return out


def write_env(values: dict):
    """Keep what is already in .env, change only the keys given."""
    cur = read_env()
    cur.update({k: v for k, v in values.items() if v is not None})
    ENV.write_text("".join(f"{k}={v}\n" for k, v in cur.items()), encoding="utf-8")
    try:
        ENV.chmod(0o600)
    except OSError:
        pass


def check_key(key: str) -> tuple[bool, str]:
    """Ask Deepgram whether the key is valid. (True, '') = valid, (False, why) = rejected or unreachable."""
    req = urllib.request.Request("https://api.deepgram.com/v1/projects", headers={"Authorization": f"Token {key}"})
    try:
        urllib.request.urlopen(req, timeout=15)
        return True, ""
    except urllib.error.HTTPError as e:
        return (False, "rejected") if e.code in (401, 403) else (True, f"could not verify (HTTP {e.code}), keeping it")
    except Exception:
        return True, "could not reach Deepgram to verify, keeping it"


def mcp_config() -> dict:
    return {"mcpServers": {"teach": {"type": "stdio", "command": ".venv/Scripts/python.exe" if WIN else ".venv/bin/python",
                                      "args": ["server.py"], "env": {}}}}


def write_mcp():
    cfg = {}
    if MCP.exists():
        try:
            cfg = json.loads(MCP.read_text())
        except ValueError:
            cfg = {}
    cfg.setdefault("mcpServers", {})["teach"] = mcp_config()["mcpServers"]["teach"]
    MCP.write_text(json.dumps(cfg, indent=2) + "\n")


def run(cmd: list[str]) -> int:
    return subprocess.call(cmd, cwd=HERE)


def status() -> dict:
    env = read_env()
    return {"python": sys.version_info >= (3, 10), "venv": PY.exists(), "deepgram_key": bool(env.get("DEEPGRAM_API_KEY") or os.environ.get("DEEPGRAM_API_KEY")),
            "speak": env.get("TEACH_SPEAK", "0") == "1", "mcp_json": MCP.exists() and "teach" in MCP.read_text()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--key-stdin", action="store_true", help="read the Deepgram key from stdin")
    ap.add_argument("--speak", action="store_true", help="let the teacher talk out loud as well")
    ap.add_argument("--no-speak", action="store_true", help="canvas only (the default)")
    ap.add_argument("--check", action="store_true", help="report status and change nothing")
    ap.add_argument("--skip-verify", action="store_true", help="do not check the key with Deepgram (offline setup, tests)")
    ap.add_argument("--skip-install", action="store_true", help="skip pip install (already done)")
    a = ap.parse_args()

    if a.check:
        s = status()
        for k, v in s.items():
            if k == "speak":
                say(f"info  speech out loud: {'on' if v else 'off (canvas only)'}")
            else:
                say(f"{'ok  ' if v else 'MISSING'}  {k}")
        return 0 if all(v for k, v in s.items() if k != "speak") else 1

    if sys.version_info < (3, 10):
        say("ERROR: Python 3.10 or newer is needed.")
        return 1

    # 1. the key: stdin, then the environment, then what is already stored, then (only if a person is typing) a prompt
    key = None
    if a.key_stdin:
        key = sys.stdin.read().strip()
    key = key or os.environ.get("DEEPGRAM_API_KEY") or read_env().get("DEEPGRAM_API_KEY")
    if not key and sys.stdin.isatty():
        import getpass
        key = getpass.getpass("Deepgram API key (input hidden; free at console.deepgram.com): ").strip()
    if not key:
        say("NEED_DEEPGRAM_KEY")
        say("Ask the user for their Deepgram API key (free at https://console.deepgram.com), then run:")
        say("  printf '%s' \"<key>\" | python3 setup.py --key-stdin")
        return 3
    ok, why = (True, "") if a.skip_verify else check_key(key)
    if not ok:
        say(f"ERROR: Deepgram {why} that key. Check it at https://console.deepgram.com and try again.")
        return 4
    if why:
        say(f"note: {why}")

    # 2. environment
    if not PY.exists():
        say("Creating .venv ...")
        if run([sys.executable, "-m", "venv", str(VENV)]) != 0:
            say("ERROR: could not create a virtual environment (on Debian/Ubuntu: apt install python3-venv).")
            return 1
    if not a.skip_install:
        say("Installing packages (this takes a minute) ...")
        if run([str(PY), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", "requirements.txt"]) != 0:
            say("ERROR: pip install failed. On Linux you may need: apt install libportaudio2")
            return 1

    # 3. config
    write_env({"DEEPGRAM_API_KEY": key, "TEACH_SPEAK": "1" if a.speak else ("0" if a.no_speak or "TEACH_SPEAK" not in read_env() else None)})
    write_mcp()
    say("Saved the key to .env (hidden) and wrote .mcp.json.")

    # 4. the microphone
    say("Testing the microphone ...")
    if run([str(PY), "listen.py", "--selftest"]) != 0:
        say("note: the microphone test failed. On macOS allow your terminal under System Settings, Privacy & Security, Microphone"
            " and Input Monitoring (for the talk key), then run: python3 setup.py --check")

    say("")
    say("DONE. Next: restart Claude Code in this folder and approve the 'teach' server, then type /teach.")
    say("Talk key: hold " + os.environ.get("TEACH_PTT", "right Option (macOS) or F9") + ". Hands-free: F10.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

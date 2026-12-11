"""setup.py bookkeeping (no network, no installs) and the canvas server's web side."""
import asyncio
import importlib
import json
import socket
import stat
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def setup_mod(tmp_path, monkeypatch):
    import setup as s
    importlib.reload(s)
    monkeypatch.setattr(s, "ENV", tmp_path / ".env")
    monkeypatch.setattr(s, "MCP", tmp_path / ".mcp.json")
    return s


def test_env_is_private_and_merges(setup_mod):
    s = setup_mod
    s.write_env({"DEEPGRAM_API_KEY": "abc123", "TEACH_SPEAK": "0"})
    s.write_env({"TEACH_SPEAK": "1", "OTHER": None})
    assert s.read_env() == {"DEEPGRAM_API_KEY": "abc123", "TEACH_SPEAK": "1"}
    assert stat.S_IMODE(s.ENV.stat().st_mode) == 0o600


def test_mcp_json_merges_with_existing_servers(setup_mod):
    s = setup_mod
    s.MCP.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    s.write_mcp()
    servers = json.loads(s.MCP.read_text())["mcpServers"]
    assert servers["other"] == {"command": "x"}
    assert servers["teach"]["args"] == ["server.py"] and "venv" in servers["teach"]["command"]


def test_no_key_asks_for_one_and_never_prints_it(setup_mod, monkeypatch, capsys):
    s = setup_mod
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["setup.py"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert s.main() == 3
    assert "NEED_DEEPGRAM_KEY" in capsys.readouterr().out


def test_rejected_key_stops_with_4_and_hides_the_key(setup_mod, monkeypatch, capsys):
    s = setup_mod
    monkeypatch.setenv("DEEPGRAM_API_KEY", "super-secret-key")
    monkeypatch.setattr(s, "check_key", lambda k: (False, "rejected"))
    monkeypatch.setattr(sys, "argv", ["setup.py"])
    assert s.main() == 4
    out = capsys.readouterr()
    assert "super-secret-key" not in out.out + out.err
    assert not s.ENV.exists()


def free_port():
    with socket.socket() as k:
        k.bind(("127.0.0.1", 0))
        return k.getsockname()[1]


def test_server_page_replay_and_mic(monkeypatch):
    port = free_port()
    monkeypatch.setenv("TEACH_PORT", str(port))
    import server
    importlib.reload(server)
    threading.Thread(target=server.run_web, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            urllib.request.urlopen(base + "/api/state", timeout=0.5)
            break
        except Exception:
            time.sleep(0.1)
    page = urllib.request.urlopen(base + "/").read().decode()
    assert "1280" in page and "layers" in page
    server.ensure_page = lambda: False                       # no browser in tests
    assert server.canvas_html("<b>hi</b>") == "ok"
    assert server.canvas_ops[-1]["html"] == "<b>hi</b>"
    server.canvas_html("<i>more</i>", append=True)
    assert len(server.canvas_ops) == 2
    server.canvas_html("<u>fresh</u>")
    assert len(server.canvas_ops) == 1
    assert "off" in server.say("hello")
    req = urllib.request.Request(base + "/api/mic", data=json.dumps({"event": "heard", "text": "fractions"}).encode(), headers={"Content-Type": "application/json"})
    assert json.load(urllib.request.urlopen(req))["ok"]
    assert server.state["heard"] == "fractions"
    server.canvas_clear()
    assert server.canvas_ops == []

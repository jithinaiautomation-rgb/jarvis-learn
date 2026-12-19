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
    import speech
    monkeypatch.setattr(speech, "enabled", lambda: False)    # the test must not depend on the student's .env
    assert "off" in server.say("hello")
    req = urllib.request.Request(base + "/api/mic", data=json.dumps({"event": "heard", "text": "fractions"}).encode(), headers={"Content-Type": "application/json"})
    assert json.load(urllib.request.urlopen(req))["ok"]
    assert server.state["heard"] == "fractions"
    server.canvas_clear()
    assert server.canvas_ops == []


def test_live_tools_and_canvas_answers(monkeypatch):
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
    server.ensure_page = lambda: False
    server.canvas_frame(title="T", kicker="K", step=1, steps=3, question="Why?")
    server.canvas_frame(step=2)                                   # only what changes
    assert server.frame_state["title"] == "T" and server.frame_state["step"] == 2 and server.frame_state["question"] == "Why?"
    server.canvas_html("<div id=a>x</div>")
    assert server.canvas_draw([{"type": "circle", "x": 1, "y": 2, "r": 3}]).startswith("drawing 1")
    server.canvas_patch("#a", text="y", add_class="ok")
    assert [o["op"] for o in server.canvas_ops] == ["html", "draw", "patch"]
    server.canvas_html("<div>fresh</div>")                         # a new page drops the old drawing and patches
    assert [o["op"] for o in server.canvas_ops] == ["html"]
    server.canvas_ask("Pick", ["a", "b"])
    qid = server.ask_state["id"]
    post = lambda path, body: json.load(urllib.request.urlopen(urllib.request.Request(base + path, data=json.dumps(body).encode()), timeout=3))
    assert post("/api/answer", {"id": qid, "value": "a"})["ok"]
    got = json.load(urllib.request.urlopen(base + "/api/answers?after=0"))["answers"]
    assert got == [{"n": 1, "id": qid, "value": "a"}]
    assert json.load(urllib.request.urlopen(base + "/api/answers?after=1"))["answers"] == []
    assert not server.ask_state                                     # answered: no longer replayed
    server.canvas_clear()
    assert not server.frame_state and not server.canvas_ops


CHROME = next((p for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/usr/bin/google-chrome", "/usr/bin/chromium") if Path(p).exists()), None)


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
def test_example_lessons_render_in_a_real_browser(monkeypatch):
    import re
    import subprocess
    port = free_port()
    monkeypatch.setenv("TEACH_PORT", str(port))
    import server
    importlib.reload(server)
    threading.Thread(target=server.run_web, daemon=True).start()
    time.sleep(0.8)
    server.ensure_page = lambda: False
    ex = ROOT / "examples"
    server.canvas_frame(title="Equal parts", kicker="Fractions", step=1, steps=3, question="How would you write it?")
    server.canvas_html((ex / "fractions-1.html").read_text())
    server.canvas_html((ex / "fractions-2.html").read_text(), append=True)
    server.canvas_draw([{"type": "circle", "x": 640, "y": 300, "r": 60}, {"type": "text", "x": 640, "y": 540, "text": "same amount"}])
    server.canvas_patch("#hint", text="Try the slider")
    server.canvas_ask("Pick one", ["alpha", "beta"])
    try:
        out = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--window-size=1280,800", "--virtual-time-budget=9000", "--dump-dom", f"http://127.0.0.1:{port}/?autostart=1"],
                             capture_output=True, text=True, timeout=90).stdout
    except subprocess.TimeoutExpired:
        pytest.skip("browser did not finish")
    assert "Equal parts" in out and "3 out of 4" in out and "Try the slider" in out
    assert "same amount" in out and ">alpha</button>" in out
    assert not re.search(r"lesson script error: [A-Za-z]", out)


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
def test_draw_anything_and_animate_in_a_real_browser(monkeypatch):
    import subprocess
    port = free_port()
    monkeypatch.setenv("TEACH_PORT", str(port))
    import server
    importlib.reload(server)
    threading.Thread(target=server.run_web, daemon=True).start()
    time.sleep(0.8)
    server.ensure_page = lambda: False
    server.canvas_html("<div id=box style='position:absolute;left:100px;top:100px'>box</div>")
    server.canvas_draw([
        {"type": "freehand", "points": [[100, 400], [200, 300], [300, 380], [400, 300]], "id": "hand"},
        {"type": "plot", "expr": "sin(x)", "xmin": 0, "xmax": 6.28, "x0": 500, "y0": 400, "sx": 50, "sy": 60, "id": "wave"},
        {"type": "polygon", "points": [[800, 300], [900, 300], [850, 380]], "id": "tri"},
        {"type": "dot", "x": 1000, "y": 300, "r": 10, "id": "ball"},
        {"type": "svg", "svg": "<circle cx='1100' cy='300' r='30' fill='#d97757'/><text x='1100' y='360'>svgtext</text>", "id": "pic"},
    ])
    server.canvas_animate("#ball", path="M1000,300 C1050,200 1150,400 1200,300", dur=2, iterations=0)
    server.canvas_animate("#box", keyframes=[{"transform": "translateX(0px)"}, {"transform": "translateX(300px)"}], dur=1)
    try:
        out = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--window-size=1280,800", "--virtual-time-budget=9000", "--dump-dom", f"http://127.0.0.1:{port}/?autostart=1"],
                             capture_output=True, text=True, timeout=90).stdout
    except subprocess.TimeoutExpired:
        pytest.skip("browser did not finish")
    for ident in ('id="hand"', 'id="wave"', 'id="tri"', 'id="ball"', 'id="pic"'):
        assert ident in out
    assert "svgtext" in out
    assert "translate(" in out                                          # the dot travelled along its path


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
def test_nothing_starts_until_you_click(monkeypatch):
    import subprocess
    port = free_port()
    monkeypatch.setenv("TEACH_PORT", str(port))
    import server
    importlib.reload(server)
    threading.Thread(target=server.run_web, daemon=True).start()
    time.sleep(0.8)
    server.ensure_page = lambda: False
    server.canvas_html("<div id=lesson>3 out of 4</div>")
    out = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--virtual-time-budget=5000", "--dump-dom", f"http://127.0.0.1:{port}/"],
                         capture_output=True, text=True, timeout=90).stdout
    assert "Click to begin" in out
    assert 'id="lesson"' not in out                      # queued behind the gate, not shown yet


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    import memory
    importlib.reload(memory)
    monkeypatch.setattr(memory, "HOME", tmp_path / "home")
    return memory


def test_memory_profile_facts_and_progress_persist(mem):
    assert "nobody yet" in mem.summary()
    mem.set_profile(name="Vaishnav", grade="9", interests=["football"], bogus="x")
    mem.set_profile(goals="pass maths")                         # only what is given changes
    mem.remember("Mixes up numerator and denominator")
    assert mem.remember("mixes up numerator and denominator") is False        # no duplicates
    mem.record("Fractions", 3, gaps=["equivalent fractions"], note="good with pizza")
    m = mem.load()                                               # a fresh read, as after a restart
    assert m["profile"] == {"name": "Vaishnav", "grade": "9", "interests": ["football"], "goals": "pass maths"}
    assert m["topics"]["Fractions"]["due"] > m["topics"]["Fractions"]["last"]
    s = mem.summary()
    assert "Vaishnav" in s and "football" in s and "Fractions (level 3/5" in s and "equivalent fractions" in s
    assert (mem.HOME / "memory.json").stat().st_mode & 0o777 == 0o600
    assert "progress" in (mem.HOME / "history.log").read_text()


def test_memory_review_schedule_and_forget(mem):
    from datetime import date, timedelta
    mem.record("Triangles", 0)                                   # level 0: due again tomorrow
    mem.record("Entropy", 5)                                     # level 5: due in 60 days
    assert mem.due() == []
    assert [k for k, _ in mem.due(date.today() + timedelta(days=2))] == ["Triangles"]
    assert sorted(k for k, _ in mem.due(date.today() + timedelta(days=61))) == ["Entropy", "Triangles"]
    mem.remember("Likes football", "interest")
    mem.set_profile(grade="9")
    assert mem.forget("football") == 1
    assert mem.forget("grade") == 1
    assert "grade" not in mem.load()["profile"] and mem.load()["facts"] == []


def test_person_md_collects_everything_known(mem):
    mem.set_profile(name="Vaishnav", grade="9", interests=["football", "space"])
    mem.remember("Learns best from pictures", "preference")
    mem.remember("Thinks heavier things fall faster", "misconception")
    mem.record("Fractions", 4, gaps=["equivalent fractions"], note="loved the pizza")
    path = mem.person_path()
    text = path.read_text()
    assert path.name == "PERSON.md" and path.parent == mem.HOME
    for needle in ("# Vaishnav", "**Grade:** 9", "football, space", "## How they like to learn", "Learns best from pictures",
                   "## Misconceptions to watch for", "heavier things fall faster", "| Fractions | 4/5 |", "equivalent fractions", "loved the pizza"):
        assert needle in text, needle
    mem.forget("pictures")                                       # the file follows the memory
    assert "Learns best from pictures" not in path.read_text()


def test_memory_tools_through_the_server(mem, monkeypatch):
    monkeypatch.setenv("TEACH_PORT", str(free_port()))
    import server
    importlib.reload(server)
    assert "nobody yet" in server.memory_recall()
    assert "saved" in server.memory_set_profile(name="Vaishnav", grade="9", interests=["space"])
    assert server.memory_remember("Has a maths test on Friday", "goal") == "remembered"
    assert server.memory_remember("has a maths test on friday", "goal") == "already known"
    assert "next review" in server.progress_record("Fractions", 3, ["equivalent fractions"])
    assert server.review_due() == "nothing due"
    out = server.memory_recall()
    assert "Vaishnav" in out and "maths test" in out and "Fractions (level 3/5" in out
    assert Path(server.person_file()).read_text().startswith("# Vaishnav")


def test_hk_md_records_everything_taught(mem):
    mem.set_profile(name="Vaishnav")
    mem.taught("Fractions", ["The bottom number counts equal slices", "The top number counts the slices you took"],
               terms={"denominator": "how many equal slices the whole is cut into"}, analogy="a pizza", summary="What a fraction means")
    mem.taught("Fractions", ["2/4 and 4/8 are the same amount"], terms={"equivalent": "different names for the same amount"})
    mem.record("Fractions", 4, gaps=["adding fractions"])
    mem.taught("Entropy", ["Heat spreads out because there are more ways to be spread out"], analogy="a crowd filling a room")
    text = mem.hk_path().read_text()
    assert mem.hk_path().name == "HK.md" and mem.hk_path().parent == mem.HOME
    for needle in ("# What I have taught Vaishnav", "## Fractions (level 4/5)", ": What a fraction means", "The bottom number counts equal slices",
                   "_Analogy:_ a pizza", "**denominator**: how many equal slices", "2/4 and 4/8 are the same amount", "adding fractions",
                   "## Entropy", "a crowd filling a room", "## Glossary", "**equivalent**"):
        assert needle in text, needle
    assert text.index("## Fractions") < text.index("## Entropy")             # in the order it was taught
    assert "Fractions" in (mem.HOME / "PERSON.md").read_text()               # PERSON.md still has the levels


def test_taught_tool_through_the_server(mem, monkeypatch):
    monkeypatch.setenv("TEACH_PORT", str(free_port()))
    import server
    importlib.reload(server)
    assert "written to HK.md (2 ideas)" == server.taught("Triangles", ["Same sides, same angles", "Moving does not change them"], {"congruent": "exactly the same shape and size"})
    assert "congruent" in Path(server.hk_file()).read_text()


def test_no_window_when_another_server_owns_the_port(monkeypatch):
    """A second teach server (another Claude session) must not open a window on every call: it reports the clash instead."""
    import server
    opened = []
    monkeypatch.setattr(server, "open_page", lambda: opened.append(1))
    monkeypatch.setitem(server.web_ok, "ok", False)
    server.web_ready.set()
    try:
        server.ensure_page()
        assert False, "should have refused"
    except server.CanvasBusy as e:
        assert "another teach server" in str(e)
    assert opened == []


def test_simultaneous_calls_open_one_window(monkeypatch):
    """Tool calls made at the same time, while the first window is still loading, share it."""
    import threading
    import server
    opened = []
    monkeypatch.setattr(server, "open_page", lambda: opened.append(1))
    monkeypatch.setitem(server.web_ok, "ok", True)
    monkeypatch.setitem(server._last_open, "t", 0.0)
    monkeypatch.setattr(server, "clients", set())
    server.web_ready.set()

    def connect_soon():
        threading.Event().wait(0.3)
        server.clients.add(object())
    threading.Thread(target=connect_soon).start()
    calls = [threading.Thread(target=server.ensure_page) for _ in range(3)]
    [t.start() for t in calls]
    [t.join() for t in calls]
    assert opened == [1]

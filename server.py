"""jarvis-learn: a canvas-only teacher.

One process, two faces:
  * an MCP server over stdio (Claude Code starts it from .mcp.json) with a handful of tools to draw on the canvas
  * a small web page on http://127.0.0.1:8780 that shows what Claude draws, and tells Claude (through listen.py) what you said

Nothing else lives here: it runs on your laptop, full screen, and nothing else is connected. Claude teaches by building interactive pages with canvas_html.
"""
import asyncio
import json
import os
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

from aiohttp import WSMsgType, web
from mcp.server.fastmcp import FastMCP

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import memory  # noqa: E402
import speech  # noqa: E402

PORT = int(os.environ.get("TEACH_PORT", "8780"))
mcp = FastMCP("teach")

clients: set = set()
canvas_ops: list[dict] = []          # replayed to a page that connects late
frame_state: dict = {}               # title, kicker, steps, question (the frame around the canvas)
ask_state: dict = {}                 # the question currently open on the canvas (replayed to a late page)
answers: list[dict] = []             # what the student answered on the canvas (listen.py prints them as ANSWERED lines)
_ask_n = {"n": 0}
loop: asyncio.AbstractEventLoop | None = None
state = {"speaking": False, "heard": ""}
web_ready = threading.Event()        # set once the web server has tried to start
web_ok = {"ok": False}               # True only if THIS process owns the canvas port
_open_lock = threading.Lock()
_last_open = {"t": 0.0}              # when we last launched a window (it may still be loading)
OPEN_GRACE = 20.0                    # seconds to wait for a launched window before launching another


# ---------------------------------------------------------------- web
async def _broadcast(op: dict):
    for ws in list(clients):
        try:
            await ws.send_str(json.dumps(op))
        except Exception:
            clients.discard(ws)


def send(op: dict):
    if loop:
        asyncio.run_coroutine_threadsafe(_broadcast(op), loop)


async def index(_):
    return web.Response(text=(HERE / "page.html").read_text(encoding="utf-8"), content_type="text/html")


async def ws_handler(request):
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    clients.add(ws)
    await ws.send_str(json.dumps({"op": "replay_start"}))     # a late page gets everything at once, without the animation
    if frame_state:
        await ws.send_str(json.dumps(dict(frame_state, op="frame")))
    for op in canvas_ops:
        await ws.send_str(json.dumps(op))
    if ask_state:
        await ws.send_str(json.dumps(ask_state))
    await ws.send_str(json.dumps({"op": "replay_end"}))
    async for msg in ws:
        if msg.type == WSMsgType.ERROR:
            break
    clients.discard(ws)
    return ws


def _local(request) -> bool:
    return request.remote in ("127.0.0.1", "::1")


async def api_mic(request):
    """listen.py: the mic went down / up / idle (shows the little dot, and cuts speech off when you start talking)."""
    if not _local(request):
        return web.Response(status=403)
    o = await request.json()
    event = str(o.get("event", ""))
    if event == "down":
        speech.stop()
    send({"op": "mic", "event": event})
    if event == "heard" and o.get("text"):
        state["heard"] = str(o["text"])[:400]
        send({"op": "heard", "text": state["heard"]})
    return web.json_response({"ok": True})


async def api_answer(request):
    """The page: the student tapped an option or sent text in the question bar."""
    if not _local(request):
        return web.Response(status=403)
    try:
        o = json.loads(await request.text())
    except ValueError:
        return web.Response(status=400)
    row = {"n": len(answers) + 1, "id": str(o.get("id", ""))[:40], "value": str(o.get("value", ""))[:500]}
    answers.append(row)
    if ask_state.get("id") == row["id"]:
        ask_state.clear()
    send({"op": "heard", "text": "You answered: " + row["value"][:120]})
    return web.json_response({"ok": True})


async def api_answers(request):
    """listen.py polls this and prints each new answer as an ANSWERED line for Claude's Monitor."""
    if not _local(request):
        return web.Response(status=403)
    try:
        after = int(request.query.get("after", "0"))
    except ValueError:
        after = 0
    return web.json_response({"answers": [a for a in answers if a["n"] > after]})


async def api_state(request):
    if not _local(request):
        return web.Response(status=403)
    return web.json_response({"speaking": speech.busy(), "speak_enabled": speech.enabled(), "viewers": len(clients)})


async def api_stop(request):
    if not _local(request):
        return web.Response(status=403)
    speech.stop()
    return web.json_response({"ok": True})


def run_web():
    global loop
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    app = web.Application()
    app.add_routes([web.get("/", index), web.get("/ws", ws_handler), web.post("/api/mic", api_mic),
                    web.get("/api/state", api_state), web.post("/api/stop", api_stop),
                    web.post("/api/answer", api_answer), web.get("/api/answers", api_answers)])
    runner = web.AppRunner(app, access_log=None)
    loop.run_until_complete(runner.setup())
    try:
        loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", PORT).start())
    except OSError as e:
        print(f"teach: port {PORT} is busy ({e}); set TEACH_PORT", file=sys.stderr, flush=True)
        web_ready.set()
        return
    web_ok["ok"] = True
    web_ready.set()
    loop.run_forever()


# ---------------------------------------------------------------- opening the page
def _browser_exe() -> str | None:
    import shutil
    for exe in (shutil.which("chrome"), shutil.which("google-chrome"), "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if exe and Path(exe).exists():
            return exe
    return None


def open_page():
    url = f"http://127.0.0.1:{PORT}/"
    exe = _browser_exe()
    if exe:
        subprocess.Popen([exe, f"--app={url}", "--window-size=1280,800"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        webbrowser.open(url)


class CanvasBusy(RuntimeError):
    pass


def ensure_page() -> bool:
    """Open the page if nobody is looking at it. True when it had to be opened (give it a moment to connect).

    Never opens a window when another teach server owns the port: that window would show the other server's canvas, never
    connect to this one, and every later tool call would open yet another. Calls made at the same time (or while a launched
    window is still loading) share one window instead of each opening their own."""
    import time
    web_ready.wait(5)
    if not web_ok["ok"]:
        raise CanvasBusy(f"The canvas port {PORT} is held by another teach server (probably another Claude Code session in "
                         f"this folder). Close that session, or give this one its own TEACH_PORT, then restart Claude Code here.")
    with _open_lock:
        if clients:
            return False
        if time.monotonic() - _last_open["t"] > OPEN_GRACE:
            open_page()
            _last_open["t"] = time.monotonic()
        for _ in range(80):
            if clients:
                break
            threading.Event().wait(0.1)
    return True


# ---------------------------------------------------------------- tools
@mcp.tool()
def canvas_html(html: str, append: bool = False) -> str:
    """Show a page on the canvas. Replaces what is there unless append=True. The stage is 1280x800 (16:10): build the
    page at that size. Inline <style> and <script> work; each script runs in its own function scope, so lessons can reuse
    variable names. Build interactive diagrams: drag, sliders, buttons, animation. Look: cream #faf9f5, ink #141413,
    clay #d97757, blue #6a9bcc, green #788c5d, Newsreader for headings, Inter for text."""
    opened = ensure_page()
    op = {"op": "html", "html": html, "append": bool(append)}
    if not append:
        canvas_ops.clear()
    canvas_ops.append(op)
    send(op)
    return "ok" + (" (opened the page)" if opened else "")


@mcp.tool()
def canvas_clear() -> str:
    """Wipe the canvas, the frame and any question back to the idle screen (start of a new topic)."""
    canvas_ops.clear()
    frame_state.clear()
    ask_state.clear()
    send({"op": "clear"})
    return "cleared"


@mcp.tool()
def canvas_frame(title: str | None = None, kicker: str | None = None, step: int | None = None, steps: int | None = None,
                 question: str | None = None, hint: str | None = None) -> str:
    """Set the frame around the lesson: a kicker (topic, small caps) and title at the top, step dots (step of steps), and the ONE
    question you are asking, in a bar at the bottom. Call it at every step: move the step on and put your current question in the bar.
    With a frame, the content area is 1280x580 (the title takes the top 112px, the question bar the bottom 108px).
    Pass only what changes; question="" hides the bar."""
    ensure_page()
    for k, v in dict(title=title, kicker=kicker, step=step, steps=steps, question=question, hint=hint).items():
        if v is not None:
            frame_state[k] = v
    if question is not None:
        ask_state.clear()                              # a new question replaces an open ask
    send(dict(frame_state, op="frame"))
    return "frame set"


@mcp.tool()
def canvas_draw(shapes: list[dict], clear_first: bool = False) -> str:
    """Draw LIVE on top of the canvas: a pen traces each shape one after another while you teach, and text types itself. Use it for
    arrows, circles around things, braces, labels, working out a calculation. Coordinates are in the content area (1280 wide, 580 high
    with a frame, 800 without). Shapes: {type:'line',x1,y1,x2,y2} {type:'arrow',x1,y1,x2,y2,label} {type:'circle',x,y,r} {type:'ellipse',x,y,rx,ry}
    {type:'rect',x,y,w,h,r} {type:'path',d} {type:'text',x,y,text,size,anchor:'start|middle|end',serif:true}.
    Draw ANYTHING: {type:'freehand',points:[[x,y],...]} a smooth hand-drawn curve through points; {type:'curve',points} same; {type:'polygon',points};
    {type:'plot',expr:'sin(x)',xmin,xmax,x0,y0,sx,sy} traces y=f(x) (x0,y0 = pixel origin, sx,sy = pixels per unit; Math functions allowed);
    {type:'dot',x,y,r,fill} a dot that pops in; {type:'svg',svg:'<circle .../><path .../>'} any SVG markup, each part pen-traced in turn then filled
    (draw pictures: a piston, a cup, a flame, a person). Common: stroke (colour), fill, width, dash ('8 6'), dur (seconds), delay, label, and id:
    give a shape an id and you can then move it with canvas_animate('#id', ...) or change it with canvas_patch('#id', ...).
    Calls queue in order, so you can sketch step by step and the student watches it happen. Drawing sits above html and does not move with it."""
    ensure_page()
    if clear_first:
        canvas_ops[:] = [o for o in canvas_ops if o["op"] != "draw"]
        send({"op": "clear_ink"})
    op = {"op": "draw", "shapes": shapes}
    canvas_ops.append(op)
    send(op)
    return f"drawing {len(shapes)} shapes"


@mcp.tool()
def canvas_animate(selector: str, keyframes: list[dict] | None = None, path: str = "", dur: float = 1.0, iterations: int = 1,
                   stagger: float = 0.0, delay: float = 0.0, easing: str = "", direction: str = "") -> str:
    """Animate anything already on the canvas, live: html elements and shapes you drew (give them an id, then use '#id'). Two ways:
    keyframes, a list of states such as [{transform:'translateX(0px)'},{transform:'translateX(400px) scale(1.5)', opacity:0.4, fill:'#d97757'}]
    (any CSS property, so move, rotate, scale, fade, recolour); or path, an SVG path string 'M100,300 C300,100 500,500 700,300' to send the element
    travelling along it (orbits, a particle through a pipe, a ball on a track). iterations=0 repeats forever. stagger offsets each matching
    element in turn (waves, falling rows). direction 'alternate' bounces back and forth. For anything physical (gravity, collisions, gas particles)
    write a requestAnimationFrame loop in canvas_html instead: window.Learn.loop((t, dt) => ...) runs every frame and stops when the page clears."""
    op = {"op": "animate", "selector": selector, "dur": dur, "iterations": iterations, "stagger": stagger, "delay": delay}
    if keyframes:
        op["keyframes"] = keyframes
    if path:
        op["path"] = path
    if easing:
        op["easing"] = easing
    if direction:
        op["direction"] = direction
    canvas_ops.append(op)
    send(op)
    return "animating"


@mcp.tool()
def canvas_patch(selector: str, html: str = "", text: str = "", add_class: str = "", remove_class: str = "", style: dict | None = None,
                 attrs: dict | None = None, remove: bool = False) -> str:
    """Change something already on the canvas without redrawing the page: find elements by CSS selector (give your elements ids) and set
    their html or text, add/remove classes, set style or attributes, or remove them. This is how a lesson changes LIVE: reveal the next line,
    turn a box green when the student is right, swap a number, fade out a hint."""
    op = {"op": "patch", "selector": selector}
    if html:
        op["html"] = html
    if text:
        op["text"] = text
    if add_class:
        op["add_class"] = add_class
    if remove_class:
        op["remove_class"] = remove_class
    if style:
        op["style"] = style
    if attrs:
        op["attrs"] = attrs
    if remove:
        op["remove"] = True
    canvas_ops.append(op)
    send(op)
    return "patched"


@mcp.tool()
def canvas_highlight(selector: str, color: str = "") -> str:
    """Point at something: a pulsing ring around the elements matching the selector, three times. Use it when you say "look here"."""
    send({"op": "highlight", "selector": selector, "color": color})
    return "pointing"


@mcp.tool()
def canvas_ask(prompt: str, options: list[str] | None = None, hint: str = "") -> str:
    """Ask the student a question in the bar at the bottom. With options, they appear as buttons; without, a text box. The answer does NOT
    come back from this call: it arrives later as an `ANSWERED: <text>` line from the listener, like a spoken `HEARD:` line. The student may
    answer out loud instead. Ask one question at a time, then stop and wait."""
    ensure_page()
    _ask_n["n"] += 1
    frame_state["question"] = prompt
    ask_state.clear()
    ask_state.update({"op": "ask", "id": f"q{_ask_n['n']}", "prompt": prompt, "options": options or [], "hint": hint})
    send(dict(ask_state))
    return "asked; wait for the answer (ANSWERED or HEARD)"


@mcp.tool()
def canvas_open() -> str:
    """Open the canvas window (it also opens by itself the first time you call canvas_html)."""
    return "opened" if ensure_page() else "already open"


@mcp.tool()
def memory_recall() -> str:
    """Read the student's permanent memory: profile (name, grade, interests...), things to remember, topics learned with levels and
    shaky spots, and what is due for review. Call this FIRST in every session and use it: greet them by name, pitch the level to their grade,
    take analogies from their interests, and offer a review of anything due."""
    return memory.summary()


@mcp.tool()
def memory_set_profile(name: str = "", grade: str = "", age: int = 0, language: str = "", interests: list[str] | None = None,
                       goals: str = "", style: str = "") -> str:
    """Save who the student is. Only what you pass changes. grade is free text ("7", "year 9", "college freshman"); interests is a list
    ("football", "minecraft") used for analogies; goals ("pass the maths exam"); style (how they like to learn). Ask for name and grade once, one
    question at a time, then save. Never save secrets."""
    p = memory.set_profile(name=name, grade=grade, age=age or None, language=language, interests=interests, goals=goals, style=style)
    return "saved: " + json.dumps(p, ensure_ascii=False)


@mcp.tool()
def memory_remember(fact: str, kind: str = "other") -> str:
    """Remember ANYTHING you learn about the student, as soon as you learn it, however small: a hobby, a misconception, that they like
    pictures to words, a strength, an exam date, how they feel about maths. One short sentence each. kind: interest, preference, strength,
    struggle, misconception, goal, life or other. Everything lands in PERSON.md. Never a password, key or anything secret."""
    return "remembered" if memory.remember(fact, kind) else "already known"


@mcp.tool()
def taught(topic: str, ideas: list[str], terms: dict[str, str] | None = None, analogy: str = "", summary: str = "") -> str:
    """Write down what you just taught, so it goes into HK.md: the ideas in plain words (one short line each), any technical terms with their plain
    meaning ({"entropy": "how many ways things can be arranged"}), the analogy you used, and a one-line summary. Call it at the end of every step or
    idea, not just at the end of a topic. HK.md is the student's record of everything they have been taught."""
    e = memory.taught(topic, ideas, terms, analogy, summary)
    return f"written to HK.md ({len(e['ideas'])} ideas)"


@mcp.tool()
def hk_file() -> str:
    """Where HK.md is: the readable record of everything taught, by topic, with terms and analogies. Rebuilt on every change."""
    return str(memory.hk_path())


@mcp.tool()
def person_file() -> str:
    """Where PERSON.md is: the readable file of everything known about the student (profile, facts, topics and levels). It is rebuilt on
    every change. Read it with the Read tool if you want the full picture."""
    return str(memory.person_path())


@mcp.tool()
def memory_forget(words: str) -> str:
    """Forget remembered facts containing all these words (or clear a profile field by its name, e.g. "grade")."""
    return f"forgot {memory.forget(words)} item(s)"


@mcp.tool()
def progress_record(topic: str, level: int, gaps: list[str] | None = None, note: str = "") -> str:
    """After a lesson, record how it went: level 0 (lost) to 5 (taught it back in their own words), the gaps found in their teach-back, and a note.
    It schedules the next review (1, 3, 7, 14, 30 or 60 days by level). Call it at the end of every topic."""
    t = memory.record(topic, level, gaps, note)
    return f"recorded; next review {t['due']}"


@mcp.tool()
def review_due() -> str:
    """Topics that are due for review today (spaced repetition). Open a session with one quick retrieval question on the most overdue."""
    d = memory.due()
    return "; ".join(f"{k} (level {t['level']}, due {t['due']}, gaps: {', '.join(t.get('gaps', [])) or 'none'})" for k, t in d) or "nothing due"


@mcp.tool()
def say(text: str) -> str:
    """Speak aloud (Deepgram text to speech). Only works when the student turned speech on (TEACH_SPEAK=1 in .env);
    otherwise it does nothing and says so, and everything must be taught on the canvas instead."""
    if not speech.enabled():
        return "speech is off: teach on the canvas"
    speech.say(text)
    return "speaking"


if __name__ == "__main__":
    threading.Thread(target=run_web, daemon=True).start()
    mcp.run()

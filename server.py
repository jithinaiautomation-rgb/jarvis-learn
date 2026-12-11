"""jarvis-learn: a canvas-only teacher.

One process, two faces:
  * an MCP server over stdio (Claude Code starts it from .mcp.json) with a handful of tools to draw on the canvas
  * a small web page on http://127.0.0.1:8780 that shows what Claude draws, and tells Claude (through listen.py) what you said

Nothing else lives here: no projector, no phone, no email. Claude teaches by building interactive pages with canvas_html.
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
import speech  # noqa: E402

PORT = int(os.environ.get("TEACH_PORT", "8780"))
mcp = FastMCP("teach")

clients: set = set()
canvas_ops: list[dict] = []          # replayed to a page that connects late
loop: asyncio.AbstractEventLoop | None = None
state = {"speaking": False, "heard": ""}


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
    for op in canvas_ops:
        await ws.send_str(json.dumps(op))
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
                    web.get("/api/state", api_state), web.post("/api/stop", api_stop)])
    runner = web.AppRunner(app, access_log=None)
    loop.run_until_complete(runner.setup())
    try:
        loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", PORT).start())
    except OSError as e:
        print(f"teach: port {PORT} is busy ({e}); set TEACH_PORT", file=sys.stderr, flush=True)
        return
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


def ensure_page() -> bool:
    """Open the page if nobody is looking at it. True when it had to be opened (give it a moment to connect)."""
    if clients:
        return False
    open_page()
    for _ in range(40):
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
    """Wipe the canvas back to the idle screen."""
    canvas_ops.clear()
    send({"op": "clear"})
    return "cleared"


@mcp.tool()
def canvas_open() -> str:
    """Open the canvas window (it also opens by itself the first time you call canvas_html)."""
    return "opened" if ensure_page() else "already open"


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

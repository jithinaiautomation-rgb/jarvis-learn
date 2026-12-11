# jarvis-learn

A canvas-only teacher for Claude Code. Claude builds interactive lessons (drag, sliders, animation) on a canvas window and teaches by
asking questions. You answer by holding a key and speaking (Deepgram speech to text), or by typing.

## Set up on a new machine

1. Clone or copy this folder, open it in Claude Code, and say: **set this up**.
2. Claude runs `setup.py`, asks you for a Deepgram API key (free at https://console.deepgram.com), creates a virtual environment,
   installs the packages, saves the key to a private `.env`, writes `.mcp.json` and tests the microphone.
3. Restart Claude Code in the folder, approve the `teach` server, then type `/teach` (or `/teach fractions`).

Without Claude: `python3 setup.py` (it asks for the key), then start Claude Code here.

## Using it

The canvas opens on a **Click to begin** screen. Click it once: that takes it full screen and the lesson starts. It is laptop only, one window.

Hold **right Option** (macOS) or **F9** (elsewhere) while you speak. **F10** toggles hands-free, **F8** cuts speech off. Change keys with
`TEACH_PTT`, `TEACH_TOGGLE`, `TEACH_STOP` in `.env`. By default the teacher is silent and writes on the canvas; run `python3 setup.py --speak`
to let it talk too.

## How it teaches

Socratic, scaffolded and Feynman-style (it explains plainly, has you teach it back, finds the gaps in your explanation, then rebuilds them with analogies): it opens with a question, makes you predict before it demonstrates, gives hints before answers, and ends with a check.
Everything is built live on the canvas: a title and step dots, one question at a time, draggable diagrams, a pen that draws arrows and labels as it
explains, maths typeset with KaTeX, and buttons to answer. `PLAYBOOK.md` is the teacher's training; `examples/` are worked lessons.

## It remembers you

Permanent memory on your laptop, in `~/.jarvis-learn/` (change it with `TEACH_HOME`): your name, grade, interests and goals, what it has noticed about how you
learn, every topic with a 0 to 5 level, where you were shaky, and when each is due for review. **`PERSON.md`** is the readable version of all of it, rebuilt on
every change. It is never committed or sent anywhere. Ask it to forget anything.

**`HK.md`** sits next to it: everything the teacher has taught you, by topic and date, with the ideas in plain words, the terms and their plain meanings, the analogies
it used and a glossary. It's your study notes, written as you learn.

## Files

`server.py` MCP tools and canvas page, `listen.py` push-to-talk, `speech.py` Deepgram helpers, `memory.py` the permanent memory and PERSON.md, `setup.py` one-shot setup,
`page.html` the canvas and its `Learn` library, `CLAUDE.md` the teacher's instructions, `PLAYBOOK.md` the teaching method, `examples/` worked lessons.

The key lives only in `.env` (gitignored, mode 600). `python3 setup.py --check` shows what is set up.

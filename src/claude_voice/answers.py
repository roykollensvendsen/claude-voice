"""A session's choice box, read out and answered by voice while the phone hook waits on it.

The phone hook opens a prompt in the book and waits on it; an answer reaches the
session through that wait and no other way. So the voice can answer only while a
hook waits. Once it has stepped aside, the box is on the screen, and the voice says
so. A spoken choice is an option's number or label, several of them, or the
owner's own words, and it must fit the question as the page's answers must.

A terminal session's approval box is read out too, but never answered by voice: the
owner answers it on the screen or the phone page. The line read out leaves the
machine for the voice's conversation, so it is built only from words known to be
plain: a command's program, up to two subcommand words, bare flags and plain paths.
Every other word is left out and counted.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
from pathlib import Path, PurePosixPath
from typing import Any

from . import prompts, transcripts

log = logging.getLogger("claude_voice.answers")

ON_SCREEN_SAY = "on the screen, answer there"  # said of a box the hook has handed to the screen
ON_THE_SCREEN = (
    "That question is not waiting for the voice any more. If it is still open, answer it on the computer's screen."
)
BOXES = frozenset({"input needed", "permission prompt"})  # what Claude Code's live record says a box is
QUEUED = "It's waiting on a question; your message is queued. Shall I read it out?"
QUEUED_APPROVAL = "It's waiting on an approval; your message is queued. Shall I read it out?"
NOTHING_PICKED = "nothing was picked: give an option's number or label, or the owner's own words"
READ_ONLY = "The voice can read this box out but not answer it. Answer it on the computer's screen or the phone page."
SPOKEN_INPUT = 120  # characters of what an approval would run that the voice is given
PATH_TOOLS = frozenset({"Read", "Edit", "Write", "NotebookEdit"})  # their box shows a file's path
PROGRAM = re.compile(r"[A-Za-z0-9._/-]{1,40}")
SUBCOMMAND = re.compile(r"[a-z][a-z-]{0,23}")  # no digits: `login s3cr3tpass` is a value, not a subcommand
#: Programs whose next words are subcommands; after any other program, such as `echo`, they may be a secret.
SUBCOMMAND_PROGRAMS = frozenset(
    {
        "apt",
        "brew",
        "cargo",
        "claude",
        "claude-voice",
        "docker",
        "gh",
        "git",
        "go",
        "kubectl",
        "make",
        "npm",
        "pip",
        "pnpm",
        "poetry",
        "systemctl",
        "uv",
        "uvx",
        "yarn",
    }
)
#: The folders a program run by its path may be named from; anywhere else, ./git may be any script.
SYSTEM_BINS = frozenset({"/usr/bin", "/bin", "/usr/local/bin"})
FLAG = re.compile(r"-[A-Za-z]|--[a-z][a-z0-9-]{0,30}")  # a bare flag, never one with its value joined on
PATH = re.compile(r"[A-Za-z0-9._~/-]+")


def fits(prompt: dict[str, Any], body: dict[str, Any]) -> str | None:
    """Why an answer does not fit its prompt, or None."""
    if prompt["kind"] == "approval":
        if body.get("decision") not in ("allow", "deny"):
            return "an approval is answered with decision allow or deny"
        return None
    answer = body.get("answer")
    if answer is None:
        return "a question is answered with answer"
    if isinstance(answer, dict):
        return None if str(answer.get("text", "")).strip() else "a free answer needs text"
    labels = [o["label"] for o in prompt["question"]["options"]]
    chosen = answer if isinstance(answer, list) else [answer]
    if len(chosen) > 1 and not prompt["question"]["multi"]:
        return "this question takes one choice"
    unknown = [c for c in chosen if c not in labels]
    return f"not an option: {', '.join(map(str, unknown))}" if unknown else None


def settle(book: prompts.Book, prompt: dict[str, Any], body: dict[str, Any], by: str, publish: Any) -> bool:
    """Give a prompt its answer, so the hook waiting on it hands it to the session.

    False, with nothing recorded, when the prompt no longer waits: a box on the screen has no
    hook left to carry an answer, so one recorded here would be reported but never given."""
    if not book.leave_waiting(prompt, "answered"):
        return False
    prompt["answer"] = {k: body[k] for k in ("answer", "decision", "reason") if k in body}
    _set_done(prompt)
    log.info(
        "prompt %s for %s answered %s from %s",
        prompt["id"],
        prompt["session"],
        json.dumps(prompt["answer"], ensure_ascii=False),
        by,
    )
    publish("prompt_closed", {"id": prompt["id"], "how": "voice" if by == "voice" else "phone"})
    return True


def _set_done(prompt: dict[str, Any]) -> None:
    """Wake the hook's wait. An asyncio event is set on its own loop, so an answer given from a
    worker thread is handed to that loop rather than set from the thread."""
    loop = prompt.get("loop")
    try:
        here = asyncio.get_running_loop()
    except RuntimeError:
        here = None
    if loop is None or loop is here:
        prompt["done"].set()
    else:
        loop.call_soon_threadsafe(prompt["done"].set)


def numbered(question: dict[str, Any]) -> list[dict[str, Any]]:
    """The options with the numbers the voice reads out, from 1."""
    return [{"number": i, **option} for i, option in enumerate(question["options"], start=1)]


def _about(p: dict[str, Any], names: dict[str, Any]) -> dict[str, Any]:
    """What every waiting prompt read to the voice starts with: its id and its session, by name."""
    return {"id": p["id"], "session": p["session"], "session_name": names.get(p["session"]) or "a session"}


def waiting(book: prompts.Book, live: list[dict[str, Any]], session: str | None = None) -> list[dict[str, Any]]:
    """The questions a hook waits on, each with its session's name and numbered options."""
    names = {str(row.get("sessionId")): row.get("name") for row in live}
    return [
        {
            **_about(p, names),
            "text": p["question"]["text"],
            "header": p["question"]["header"],
            "options": numbered(p["question"]),
            "multi": p["question"]["multi"],
            "asked_at": p["asked_at"],
        }
        for p in book.items.values()
        if p["kind"] == "question" and _held(book, p) and session in (None, p["session"])
    ]


def _held(book: prompts.Book, p: dict[str, Any]) -> bool:
    """Whether a hook holds the prompt for an answer now: it waits, and a hook waits on it."""
    return book.answerable(p) and book.hook_waits(p)


def _keylike(word: str) -> bool:
    """Whether a word looks like a key or a hash: long, and mixed case or letters with digits."""
    for part in word.split("/"):
        mixed = any(c.isupper() for c in part) and any(c.islower() for c in part)
        digits = any(c.isdigit() for c in part) and any(c.isalpha() for c in part)
        if (len(part) >= 16 and mixed) or (len(part) >= 20 and digits):
            return True
    return False


def _plain_path(word: str) -> bool:
    return ("/" in word or word.startswith(".")) and bool(PATH.fullmatch(word)) and not _keylike(word)


def _subcommands(words: list[str]) -> int:
    """How many words straight after the program may be read as its subcommands."""
    # RULE: only a known program shows the words after it
    return 2 if _program_name(words[0]) in SUBCOMMAND_PROGRAMS else 0


def _program_name(word: str) -> str | None:
    """The name a program is read by, or None when its name must not be said.

    A script at ./git is not git, so a program run by a path is named only from a system folder.
    """
    if "/" not in word:
        return word
    path = PurePosixPath(word)
    # RULE: a program run by a path is named only from a system folder
    if str(path.parent) not in SYSTEM_BINS:
        return None
    # RULE: a program run by its path is named only when known
    return path.name if path.name in SUBCOMMAND_PROGRAMS else None


def _plain_command(command: str) -> tuple[list[str], int]:
    """The words of a command known to be plain, and how many others were left out."""
    try:
        words = shlex.split(command)
    except ValueError:
        return [], max(1, len(command.split()))
    shown: list[str] = []
    leading = True  # still in the words straight after the program
    for i, word in enumerate(words):
        if i == 0:
            plain = bool(PROGRAM.fullmatch(word)) and not _keylike(word)
        elif leading and i <= _subcommands(words) and len(shown) == i and SUBCOMMAND.fullmatch(word):
            plain = True  # up to two subcommand words, straight after the program
        else:
            leading = False
            plain = bool(FLAG.fullmatch(word)) or _plain_path(word)
        # RULE: a box read to the voice carries only words known to be plain
        if plain:
            shown.append(_said(word, i == 0))
    return shown, len(words) - len(shown)


def _said(word: str, program: bool) -> str:
    """How a plain word is read out. A name can hold a secret, so a path is said only as a
    path, and a program run by its path only by a known program's name."""
    if program:
        return _program_name(word) or "a program"
    # RULE: a path is read to the voice by its kind never its name
    return "a path" if _plain_path(word) else word


def spoken(tool: str, text: str, cut: bool = False) -> str:
    """What an approval would run, as the voice is given it: plain words only, and short."""
    if tool == "Bash":
        shown, left_out = _plain_command(text)
        line = " ".join(shown) + (f" and {left_out} more words" if left_out else "")
    elif tool in PATH_TOOLS and _plain_path(text) and not cut:
        line = f"{tool} a file"  # neither the file's name nor an edit's new text is read out
    else:
        line = tool
    return line if len(line) <= SPOKEN_INPUT else line[:SPOKEN_INPUT].rstrip() + "…"


def boxes_waiting(book: prompts.Book, live: list[dict[str, Any]], session: str | None = None) -> list[dict[str, Any]]:
    """The approval boxes a hook waits on, or has handed to the screen, to read out: each one's
    session, tool and plain line. One on the screen says so, and is never to be answered."""
    names = {str(row.get("sessionId")): row.get("name") for row in live}
    return [
        {
            **_about(p, names),
            "tool": p.get("tool", ""),
            "input": spoken(str(p.get("tool", "")), str(p.get("input", "")), bool(p.get("cut"))),
            "asked_at": p["asked_at"],
            **({"on_screen": True, "say": ON_SCREEN_SAY} if p.get("state") == "on_screen" else {}),
        }
        for p in book.items.values()
        # RULE: an approval box a hook waits on is listed for the voice
        if p["kind"] == "approval" and _listed(book, p) and session in (None, p["session"])
    ]


def _listed(book: prompts.Book, p: dict[str, Any]) -> bool:
    """Whether an approval box is read to the voice: held by a hook, or handed to the screen."""
    # RULE: a box handed to the screen at once is listed as on the screen
    return _held(book, p) or p.get("state") == "on_screen"


def _label(question: dict[str, Any], said: Any) -> Any:
    """The option a spoken choice names, by number or by label in any case; else what was said."""
    options = question["options"]
    text = str(said).strip()
    # RULE: an option is chosen by its number or its label
    # RULE: a number written as a superscript is refused with the options
    # isdigit alone takes '²', which int() cannot read; only plain 0-9 is a number here.
    if text.isascii() and text.isdigit() and 1 <= int(text) <= len(options):
        return options[int(text) - 1]["label"]
    return next((o["label"] for o in options if o["label"].casefold() == text.casefold()), said)


def body_for(question: dict[str, Any], choice: Any, own_words: str | None) -> dict[str, Any]:
    """The answer the page would have sent for this spoken choice, or an error."""
    if (choice is None) == (own_words is None):
        return {"error": "give either a choice from the options or the owner's own words, not both"}
    if own_words is not None:
        return {"answer": {"text": own_words}}
    said = [c for c in (choice if isinstance(choice, list) else [choice]) if str(c).strip()]
    # RULE: an empty pick is refused
    if not said:
        return {"error": NOTHING_PICKED}
    # RULE: a choice named twice counts once
    picked = list(dict.fromkeys(_label(question, c) for c in said))
    return {"answer": picked if len(picked) > 1 or question["multi"] else picked[0]}


def answer(
    book: prompts.Book, prompt_id: str, choice: Any, own_words: str | None, publish: Any = None
) -> tuple[int, dict[str, Any]]:
    """Answer a waiting question by voice: the status, and what to tell the owner."""
    prompt = book.items.get(prompt_id)
    # RULE: a question no hook waits on is refused as on the screen
    if prompt is None or prompt["answer"] is not None:
        return 410, {"answered": False, "status": 410, "say": ON_THE_SCREEN}
    # RULE: the voice question tool refuses a box on the screen before its kind check
    if prompt.get("state") == "on_screen":
        return 410, {"answered": False, "status": 410, "say": ON_SCREEN_SAY}
    if prompt["kind"] != "question":
        return 409, {"answered": False, "error": "this is a tool call to approve; use approve or deny"}
    if not book.hook_waits(prompt):
        return 410, {"answered": False, "status": 410, "say": ON_THE_SCREEN}
    body = body_for(prompt["question"], choice, own_words)
    # RULE: a spoken choice that is not an option is refused with the options
    reason = body.get("error") or fits(prompt, body)
    if reason:
        return 409, {"answered": False, "error": reason, "options": numbered(prompt["question"])}
    if not settle(book, prompt, body, "voice", publish or book.publish):
        return 410, {"answered": False, "status": 410, "say": ON_THE_SCREEN}
    return 200, {"answered": True, "answer": body["answer"]}


def news(prompt: dict[str, Any], live: list[dict[str, Any]]) -> tuple[str, str, str] | None:
    """The news item for a question or an approval a hook has started waiting on, or None."""
    if prompt.get("kind") not in ("question", "approval"):
        return None
    name = next((str(r["name"]) for r in live if str(r.get("sessionId")) == prompt["session"] and r.get("name")), "")
    who = name or "A session"
    # RULE: an approval box is news once a hook waits on it
    if prompt["kind"] == "approval":
        return who, "needs_answer", f"{who} asks to run {prompt.get('tool') or 'a tool'}"
    return who, "needs_answer", f"{who} asks: {prompt['question']['text']}"


def waiting_on(row: dict[str, Any], book: prompts.Book, projects_dir: Path) -> dict[str, Any] | None:
    """The box a running session waits on, from its live record: a question or an approval, or None.

    A message sent to it is queued and gets in once the box is answered, so the voice is told
    what holds it up. A question a hook holds comes from the book; otherwise from the transcript.
    """
    waiting_for = row.get("waitingFor")
    # RULE: a message to a session waiting on a box says what it waits on
    if row.get("status") != "waiting" or waiting_for not in BOXES:
        return None
    sid = str(row.get("sessionId"))
    kind = "approval" if waiting_for in transcripts.PERMISSION_WAITS else "question"
    prompt = _held_prompt(book, sid, kind)
    prompt_id = prompt["id"] if prompt else None
    if kind == "approval":
        return {"kind": kind, "question": None, "options": [], "prompt_id": prompt_id}
    asked = prompt["question"] if prompt is not None else _scanned_question(row, sid, projects_dir, waiting_for)
    return {"kind": kind, "question": asked["text"], "options": numbered(asked), "prompt_id": prompt_id}


def _held_prompt(book: prompts.Book, sid: str, kind: str) -> dict[str, Any] | None:
    """The unanswered box of this kind that a hook still holds for the session, or None."""
    held = [p for p in book.items.values() if p["session"] == sid and p["kind"] == kind and p["answer"] is None]
    return next((p for p in held if _held(book, p)), None)


def _scanned_question(row: dict[str, Any], sid: str, projects_dir: Path, waiting_for: Any) -> dict[str, Any]:
    """The open question as the session's transcript shows it, shaped like a held one."""
    scanned = transcripts.open_question(sid, str(row.get("cwd")), projects_dir, waiting_for) or {}
    return {"text": scanned.get("text"), "options": [{"label": label} for label in scanned.get("options", [])]}


def queued_behind(row: dict[str, Any] | None, book: prompts.Book, projects_dir: Path) -> dict[str, Any]:
    """What to add to a sent message's answer when its session waits on a box; else nothing."""
    box = waiting_on(row, book, projects_dir) if row else None
    if box is None:
        return {}
    return {"waiting_on": box, "say": QUEUED if box["kind"] == "question" else QUEUED_APPROVAL}

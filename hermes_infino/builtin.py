"""Hermes's built-in memory files, MEMORY.md and USER.md, read so the
`memory` table keeps up with them whoever writes them.

Hermes tells a memory provider about a built-in memory write only when the
agent's own memory tool makes it (`on_memory_write`). Its background review -
a copy of the agent Hermes starts every few turns (`memory.nudge_interval`)
to save what a conversation taught it - writes the same files with every
memory provider switched off, and a person may edit them by hand. So the
provider compares the files with the rows it keeps from them (`memory` rows
of origin `builtin:memory` / `builtin:user`, on this machine) at its start
and after each turn: an entry no row holds is added, credited to the profile's
owner, and a row whose entry has left the file is deleted, here and in the
cloud.

Who wrote an entry is noted as it is written (`note_writers`): the review is
a copy of the agent, and Hermes runs the plugins' tool hooks for its memory
tool calls under the id of the session whose turn it follows (traces.py). An
entry a turn that was not the owner's own wrote is noted with the group chat
that turn was in, if any, before Hermes writes it to the file, so no
comparison, in any process, finds it first: a MEMORY.md entry is then kept
for that chat alone, and a USER.md entry is never taken for the owner's. An
entry no turn noted - a hand edit, a write in the owner's own session - is
the owner's.

A file that is missing or cannot be read says nothing: no row is deleted for
it. Entries are compared scrubbed of secrets, as Hermes scrubs what it hands
a provider, and a row of a USER.md entry may carry the "About <name>: "
prefix the provider writes it under.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from . import config
from .chats import UNATTRIBUTED

try:  # Hermes's own separator of a memory file's entries.
    from tools.memory_tool_store import ENTRY_DELIMITER
except ImportError:  # pragma: no cover - only outside a Hermes install
    ENTRY_DELIMITER = "\n§\n"

logger = logging.getLogger(__name__)

# Each built-in memory target and its file under the profile's `memories/`.
FILES = {"memory": "MEMORY.md", "user": "USER.md"}
MEMORIES_DIR = "memories"
# Beside the plugin's databases: held while the files and the rows are compared
# and while a built-in memory row is added, so two processes of one profile
# never add the same entry twice.
LOCK_FILE = "builtin.lock"
# The start of the prefix a USER.md entry's row is written under.
ABOUT = "About "
ABOUT_END = ": "
# Beside the plugin's databases: the entries of the memory files that a turn
# which was not the owner's own wrote, with the group chats such turns were in
# (JSON: target -> entry -> {"chats": [chat key...], "at": milliseconds}, and
# "out": milliseconds on a note whose entry was taken out of its file and that
# nothing has noted since), and the lock its writers take.
WRITERS = "builtin_writers.json"
WRITERS_LOCK = "builtin_writers.lock"
# The most a reader or writer of that note waits for another process holding
# it: the tool hook that notes an entry runs before Hermes's memory tool
# writes, and Hermes refuses every tool call while a pre_tool_call hook hangs.
WRITERS_LOCK_WAIT_S = 5.0
# How often a bounded wait for one of the profile's locks tries it again.
LOCK_RETRY_S = 0.05
# What an earlier version kept instead: when the group chats last had a turn.
# Found with no note of writers, it means an entry not compared yet may be a
# group's, which nothing now says (_read_writers).
EARLIER_WRITERS = "review_chats.json"
# How long a note of an entry no file holds is kept: Hermes may hold a write for
# approval (`/memory pending`) before it reaches the file.
WRITER_NOTE_KEEP_MS = 30 * 24 * 60 * 60 * 1000
# Where Hermes keeps the memory writes it holds for approval, under its home:
# one JSON record each, the write's arguments under "payload".
HELD_WRITES_DIR = ("pending", "memory")
# The memory tool's operations that write their `content` as an entry whole: an
# add, and a replace (one Hermes held for approval before it took replace away).
WHOLE_ENTRY_ACTIONS = ("add", "replace")


def read_entries(home: Path, target: str) -> Optional[list[str]]:
    """The entries of a target's file, as Hermes parses them (split on its
    separator, stripped, empty ones dropped, first of each kept); None when
    the file is missing or cannot be read."""
    path = Path(home) / MEMORIES_DIR / FILES[target]
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    return list(dict.fromkeys(e for e in (x.strip() for x in raw.split(ENTRY_DELIMITER)) if e))


def entry_of(text: str, entries: set[str]) -> Optional[str]:
    """The entry a row's text holds: the text itself, or what follows an
    "About <name>: " prefix; None when it holds none of `entries`."""
    if text in entries:
        return text
    if text.startswith(ABOUT):
        at = text.find(ABOUT_END)
        while at != -1:
            rest = text[at + len(ABOUT_END):]
            if rest in entries:
                return rest
            at = text.find(ABOUT_END, at + 1)
    return None


def compare(entries: list[str], rows: list) -> tuple[list[str], list]:
    """The entries no row holds, in file order, and the rows whose entry is
    gone. `rows` are (personal, row) pairs, as `Backend.builtin_rows` gives."""
    present = set(entries)
    held = set()
    stale = []
    for flagged in rows:
        entry = entry_of(str(flagged[1].get("content") or ""), present)
        if entry is None:
            stale.append(flagged)
        else:
            held.add(entry)
    return [e for e in entries if e not in held], stale


@contextmanager
def lock(state_dir: Path, name: str = LOCK_FILE, wait_s: Optional[float] = None) -> Iterator[None]:
    """One of the profile's locks beside its databases, across processes: by
    default the one for built-in memory rows (LOCK_FILE). With `wait_s`, it
    waits at most that long for another holder (TimeoutError past it)."""
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    with open(Path(state_dir) / name, "a") as f:
        if wait_s is None:
            fcntl.flock(f, fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + wait_s
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"{name} is held by another process") from None
                    time.sleep(LOCK_RETRY_S)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


# -- who wrote an entry ---------------------------------------------------------------

def call_entries(args: Any) -> tuple[str, list[str]]:
    """The file a call of Hermes's memory tool writes to (its target) and the
    entries it writes whole, as the file will hold them (stripped): an add's
    content, or each such operation's in a batch. A patch's edited entry is
    known once the call ran (`patched_entries`)."""
    call = args if isinstance(args, dict) else {}
    target = str(call.get("target") or "")
    if target not in FILES:  # Hermes writes nothing without a target it knows
        return target, []
    operations = call.get("operations")
    found = []
    for op in operations if isinstance(operations, list) and operations else [call]:
        if not isinstance(op, dict) or str(op.get("action") or "") not in WHOLE_ENTRY_ACTIONS:
            continue
        text = op.get("content") or op.get("new_text")
        if isinstance(text, str) and text.strip():
            found.append(text.strip())
    return target, list(dict.fromkeys(found))


def patched_entries(answer: Any) -> list[str]:
    """The entries a call of Hermes's memory tool edited in place (a patch),
    as its answer reports them: a single patch's, or each of a batch's."""
    if not isinstance(answer, dict):
        return []
    many = answer.get("patched_entries_after")
    found = [answer.get("patched_entry_after"), *(many.values() if isinstance(many, dict) else ())]
    return list(dict.fromkeys(e.strip() for e in found if isinstance(e, str) and e.strip()))


# Batches of Hermes's memory tool that remove entries and add others in one
# call: a consolidation, whose removed entries are earlier versions of what
# it added, not things forgotten. Noted by the tool hook before Hermes runs
# the call (traces.py), keyed by the call's id, and read when Hermes reports
# each removal to the provider with that id (`on_memory_write`). Held in this
# process only: the report follows the hook within the same call.
_consolidations: dict[str, tuple[str, list[str]]] = {}
_consolidations_lock = threading.Lock()
# Calls noted at once; the oldest is dropped past it (a call whose report
# never came).
MAX_NOTED_CONSOLIDATIONS = 256


def note_consolidation(tool_call_id: str, args: Any) -> None:
    """Note a call of Hermes's memory tool that removes some entries and
    adds others in one batch: its target and the entries it adds."""
    call = args if isinstance(args, dict) else {}
    operations = call.get("operations")
    if not tool_call_id or not isinstance(operations, list):
        return
    actions = {str(op.get("action") or "") for op in operations if isinstance(op, dict)}
    _, added = call_entries(call)
    if "remove" not in actions or not added:
        return
    with _consolidations_lock:
        _consolidations[tool_call_id] = (str(call.get("target") or ""), added)
        while len(_consolidations) > MAX_NOTED_CONSOLIDATIONS:
            _consolidations.pop(next(iter(_consolidations)))


def end_consolidation(tool_call_id: str) -> None:
    """Drop the note of call `tool_call_id` once it ran: Hermes reported each
    of its operations to the provider during the call."""
    with _consolidations_lock:
        _consolidations.pop(tool_call_id or "", None)


def consolidation_of(tool_call_id: str) -> list[str]:
    """The entries the batch call `tool_call_id` added, when it was a
    consolidation (`note_consolidation`); none otherwise."""
    with _consolidations_lock:
        noted = _consolidations.get(tool_call_id or "")
    return list(noted[1]) if noted else []


def _words(text: str) -> set[str]:
    """The words of an entry that say what it is about: lower-cased, without
    STOP_WORDS and one-letter tokens (the "s" of "Dana's")."""
    return {w for w in re.findall(r"\w+", text.lower()) if len(w) > 1 and w not in STOP_WORDS}


def carried_into(removed: str, added: list[str]) -> list[str]:
    """The entries of `added` that carry the entry `removed`: at least
    TIED_MIN_WORDS of its words (_words) and TIED_SHARE of them. That is what
    a batch's removal was folded into. A batch also removes and adds
    unrelated entries in one call ("forget X, remember Y"), often about the
    same person; a removal no added entry carries is a forget, not an earlier
    version. When unsure, it is a forget."""
    words = _words(removed)
    if len(words) < TIED_MIN_WORDS:
        return []
    return [a for a in added
            if len(words & _words(a)) >= max(TIED_MIN_WORDS, TIED_SHARE * len(words))]


# -- replacements in flight, across processes --------------------------------------

# Beside the plugin's databases: the calls of Hermes's memory tool that replace
# entries (a patch, a consolidation) and have run in some process of the
# profile without that process's provider having kept their earlier versions
# yet (JSON: call id -> {"target": target, "left": operations to report,
# "spans": the old_text of each, "at": milliseconds}), and the lock its
# writers take. While one is noted, a file comparison in any process leaves
# the target's stale rows that hold one of its spans for the next comparison:
# deleting one first would leave the replacement nothing to keep. Every other
# stale row (an approved removal, a hand edit) is deleted as before.
REPLACING = "builtin_replacing.json"
REPLACING_LOCK = "builtin_replacing.lock"
# How long a note of a replacement in flight holds: past it, a process that
# never reported the call (a crash, or Hermes's background review, which runs
# with providers off) holds up no deletion.
REPLACING_KEEP_MS = 60 * 1000
# What an added entry must carry of a removed entry's words to be what the
# removal was folded into (carried_into): this share of them, and at least
# this many. A shared subject alone ("Dana", "User") never ties two entries.
TIED_SHARE = 0.75
TIED_MIN_WORDS = 2
# Words that say nothing of what an entry is about, and the subject Hermes
# writes USER.md entries under.
STOP_WORDS = frozenset("""
a an and are as at be been but by for from has have he her his i in is it its me my of on or our she so that
the their them they this to was we were will with you your user users
""".split())
# The memory tool's operations whose earlier entry a provider keeps.
REPLACING_ACTIONS = ("patch", "replace")


def replacing_operations(args: Any) -> tuple[str, int, list[str]]:
    """A call of Hermes's memory tool's target, how many of its operations
    may keep an earlier version (each patch, and each removal of a batch that
    also adds), and the text each of those names in the entry it replaces
    (its `old_text`: Hermes's own match is that text within one entry)."""
    call = args if isinstance(args, dict) else {}
    target = str(call.get("target") or "")
    operations = call.get("operations")
    ops = [op for op in (operations if isinstance(operations, list) and operations else [call])
           if isinstance(op, dict)]
    adds = any(str(op.get("action") or "") == "add" for op in ops)
    replacing_ops = [op for op in ops if str(op.get("action") or "") in REPLACING_ACTIONS
                     or (adds and str(op.get("action") or "") == "remove")]
    spans = [str(op.get("old_text")).strip() for op in replacing_ops
             if isinstance(op.get("old_text"), str) and str(op.get("old_text")).strip()]
    return target, len(replacing_ops), list(dict.fromkeys(spans))


def note_replacing(state_dir: Path, tool_call_id: str, args: Any) -> None:
    """Before a call of Hermes's memory tool runs: note it while it replaces
    entries, so no comparison deletes their rows before they are kept."""
    target, n, spans = replacing_operations(args)
    if not tool_call_id or not n or not spans or target not in FILES:
        return
    config.make_private_dir(Path(state_dir))
    with lock(state_dir, REPLACING_LOCK, WRITERS_LOCK_WAIT_S):
        notes = _read_replacing(state_dir)
        notes[tool_call_id] = {"target": target, "left": n, "spans": spans, "at": _now_ms()}
        _write_replacing(state_dir, notes)


def done_replacing(state_dir: Path, tool_call_id: str, all_of_it: bool = False) -> None:
    """One operation of call `tool_call_id` was kept (or, with `all_of_it`,
    the call wrote nothing a provider will keep: it failed, or was held for
    approval); the note goes once none is left."""
    if not tool_call_id or not (Path(state_dir) / REPLACING).exists():
        return
    with lock(state_dir, REPLACING_LOCK, WRITERS_LOCK_WAIT_S):
        notes = _read_replacing(state_dir)
        note = notes.get(tool_call_id)
        if note is None:
            return
        note["left"] = 0 if all_of_it else int(note.get("left") or 0) - 1
        if note["left"] <= 0:
            del notes[tool_call_id]
        _write_replacing(state_dir, notes)


def replacing(state_dir: Path) -> dict[str, list[str]]:
    """Per target, the texts that name the entries a replacement in flight
    replaces (note_replacing): a row holding one of them is that call's to
    keep. Raises when the note cannot be read."""
    if not (Path(state_dir) / REPLACING).exists():
        return {}
    with lock(state_dir, REPLACING_LOCK, WRITERS_LOCK_WAIT_S):
        notes = _read_replacing(state_dir)
    out: dict[str, list[str]] = {}
    for note in notes.values():
        out.setdefault(str(note.get("target")), []).extend(str(s) for s in note.get("spans") or [] if s)
    return out


def _live(note: Any, now: int) -> bool:
    """Whether a note of a replacement in flight still holds: made at most
    REPLACING_KEEP_MS ago. One dated after now (a clock put back) holds no
    longer, so a clock's step never holds deletions up past that time."""
    if not isinstance(note, dict):
        return False
    try:
        age = now - int(note.get("at") or 0)
    except (TypeError, ValueError):
        return False
    return 0 <= age <= REPLACING_KEEP_MS


def _read_replacing(state_dir: Path) -> dict:
    """The note of replacements in flight, without those past
    REPLACING_KEEP_MS; a damaged one is begun again (it only ever holds up
    deletions)."""
    try:
        notes = json.loads((Path(state_dir) / REPLACING).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.info("infino: could not read the replacements in flight; begun again: %s", e)
        return {}
    if not isinstance(notes, dict):
        return {}
    now = _now_ms()
    return {k: v for k, v in notes.items() if _live(v, now)}


def _write_replacing(state_dir: Path, notes: dict) -> None:
    fresh = Path(state_dir) / (REPLACING + ".tmp")
    fresh.write_text(json.dumps(notes))
    os.replace(fresh, Path(state_dir) / REPLACING)


def remove_from_files(texts: dict[str, list[str]]) -> int:
    """Remove the entries holding exactly one of `texts[target]` from each
    of Hermes's built-in memory files named, through Hermes's own store (its
    lock and its check for a file changed under it), so a forgotten entry is
    not found again by the next comparison and stays out of the agent's
    context. How many were removed; none outside a Hermes install."""
    try:
        from tools.memory_tool import load_on_disk_store
    except ImportError:  # pragma: no cover - only outside a Hermes install
        return 0
    store = load_on_disk_store()
    removed = 0
    for target, forms in texts.items():
        if target not in FILES:
            continue
        wanted = {t.strip() for t in forms if t and t.strip()}
        entries = list(store.memory_entries if target == "memory" else store.user_entries)
        for entry in entries:
            if entry.strip() in wanted:
                result = store.remove(target, entry, matched_entry=entry)
                removed += bool(isinstance(result, dict) and result.get("success"))
    return removed


def note_writers(state_dir: Path, home: Path, target: str, entries: list[str], chat: str) -> None:
    """Note that a turn which was not the owner's own wrote `entries` to a
    target's file, in `chat` (a group chat's key, UNATTRIBUTED when nothing
    says which turn it was, "" for no group chat). An entry several such turns
    wrote keeps each of their chats. Raises when the note cannot be written."""
    if not entries or target not in FILES:
        return
    config.make_private_dir(Path(state_dir))
    with lock(state_dir, WRITERS_LOCK, WRITERS_LOCK_WAIT_S):
        notes, _ = _read_writers(state_dir, home)
        now = _now_ms()
        for entry in entries:
            note = notes.setdefault(target, {}).setdefault(entry, {"chats": []})
            if chat and chat not in note["chats"]:
                note["chats"].append(chat)
            note["at"] = now
            note.pop("out", None)  # written again: no longer one to drop
        _write_writers(state_dir, notes)


def mark_taken_out(state_dir: Path, home: Path, taken_out: dict[str, list[str]],
                   seen: dict[str, dict[str, dict]]) -> dict[str, list[str]]:
    """Mark the notes of entries about to be taken out of their files (target
    -> entries), so that once an entry has left its file its note is dropped
    (drop_writers, writer_notes): the row that keeps it for its chat has what
    the note said, and a note left behind would take a later entry of the same
    text, the owner's own, for that chat's. Only a note still as the
    comparison read it (`seen`, from writer_notes) is marked: one noted since
    is a write in flight in another session, which the comparison has not
    seen, and its entry stays in the file until the next comparison. Returns
    the entries marked, the ones to take out. Raises when the note cannot be
    read or written."""
    marked: dict[str, list[str]] = {}
    with lock(state_dir, WRITERS_LOCK, WRITERS_LOCK_WAIT_S):
        notes, changed = _read_writers(state_dir, home)
        now = _now_ms()
        for target, entries in taken_out.items():
            noted = notes.get(target, {})
            for entry in entries:
                note, was = noted.get(entry), seen.get(target, {}).get(entry)
                if note is None or was is None or (note["chats"], note["at"]) != (was["chats"], was["at"]):
                    continue
                note["out"] = now
                marked.setdefault(target, []).append(entry)
                changed = True
        if changed:
            _write_writers(state_dir, notes)
    return marked


def drop_writers(state_dir: Path, home: Path) -> None:
    """Drop the notes marked taken out (mark_taken_out) whose entry has left
    its file, and no write Hermes holds for approval carries: one that does
    writes it again later, as its chat's. An entry its file holds again keeps
    its note, as does every entry while the writes held cannot be read. A
    drop that fails is done by the next read of the notes (writer_notes).
    Raises when the note cannot be read or written."""
    with lock(state_dir, WRITERS_LOCK, WRITERS_LOCK_WAIT_S):
        notes, changed = _read_writers(state_dir, home)
        if _drop_stale(notes, home) or changed:
            _write_writers(state_dir, notes)


def writer_notes(state_dir: Path, home: Path) -> dict[str, dict[str, dict]]:
    """The note of writers as kept: target -> entry -> {"chats", "at", and
    "out" when marked taken out}. Notes of entries no file holds any longer
    are dropped once marked taken out (drop_writers) or WRITER_NOTE_KEEP_MS
    old. Raises when the note cannot be read or set right."""
    with lock(state_dir, WRITERS_LOCK, WRITERS_LOCK_WAIT_S):
        notes, changed = _read_writers(state_dir, home)
        if _drop_stale(notes, home) or changed:
            _write_writers(state_dir, notes)
    return notes


def writers(state_dir: Path, home: Path) -> dict[str, dict[str, list[str]]]:
    """The noted writers of the memory files' entries: target -> entry -> the
    group chats of the turns that wrote it ([] for none); see writer_notes.
    Raises when the note cannot be read or set right."""
    return chats_of(writer_notes(state_dir, home))


def chats_of(notes: dict[str, dict[str, dict]]) -> dict[str, dict[str, list[str]]]:
    """target -> entry -> the noted group chats, of a note of writers."""
    return {target: {entry: list(note["chats"]) for entry, note in noted.items()} for target, noted in notes.items()}


def _drop_stale(notes: dict, home: Path) -> bool:
    """Drop, in place, the notes of entries no file holds: those marked taken
    out that no write held for approval carries, and those WRITER_NOTE_KEEP_MS
    old. Whether any was dropped."""
    held = {target: set(read_entries(home, target) or ()) for target in FILES}
    oldest = _now_ms() - WRITER_NOTE_KEEP_MS
    awaiting: Optional[set[str]] = None
    dropped = False
    for target, noted in notes.items():
        for entry in [e for e in noted if e not in held.get(target, ())]:
            note = noted[entry]
            if "out" in note and awaiting is None:
                awaiting = held_for_approval(home)
            if note["at"] < oldest or ("out" in note and awaiting is not None and entry not in awaiting):
                del noted[entry]
                dropped = True
    return dropped


def held_for_approval(home: Path) -> Optional[set[str]]:
    """The entries the memory writes Hermes holds for approval would write
    (`/memory pending`), stripped; None when they cannot be read. A held
    write is matched by its text alone: Hermes keeps no session or chat with
    it, and approving it writes the file with no tool hook. So the owner's
    own held write of a group entry's text keeps that group's marked note,
    and once approved it is taken out of the file as the group's, recalled
    only there. That is the side of the doubt that keeps a group's note out
    of every chat."""
    found: set[str] = set()
    folder = Path(home).joinpath(*HELD_WRITES_DIR)
    try:
        records = sorted(folder.glob("*.json")) if folder.is_dir() else []
        for path in records:
            record = json.loads(path.read_text(encoding="utf-8-sig"))
            payload = record.get("payload") if isinstance(record, dict) else None
            if not isinstance(payload, dict):
                continue
            ops = payload.get("operations")
            for op in [payload, *(ops if isinstance(ops, list) else [])]:
                if isinstance(op, dict) and isinstance(op.get("content"), str) and op["content"].strip():
                    found.add(op["content"].strip())
    except (OSError, ValueError) as e:
        logger.info("infino: could not read the memory writes held for approval: %s", e)
        return None
    return found


def _now_ms() -> int:
    return int(time.time() * 1000)


def _read_writers(state_dir: Path, home: Path) -> tuple[dict, bool]:
    """The note of writers (call with WRITERS_LOCK held), and whether it had to
    be set right. A note that is damaged is begun again, with every entry the
    files hold now noted UNATTRIBUTED: one of them may be a group's whose note
    is lost, and an entry already kept is not added again. So is one an
    earlier version left none of (EARLIER_WRITERS), whose own note it removes.
    Raises when the note cannot be read or written at all."""
    path = Path(state_dir) / WRITERS
    earlier = Path(state_dir) / EARLIER_WRITERS
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            return _parsed(text), False
        except (ValueError, AttributeError, TypeError, KeyError) as e:
            logger.warning("infino: could not read who wrote the memory files' entries; every entry they hold now "
                           "is taken as no one's: %s", e)
    elif not earlier.exists():
        return {}, False
    now = _now_ms()
    notes = {target: {entry: {"chats": [UNATTRIBUTED], "at": now} for entry in read_entries(home, target) or ()}
             for target in FILES}
    _write_writers(state_dir, notes)
    earlier.unlink(missing_ok=True)
    return notes, True


def _parsed(text: str) -> dict:
    """A note of writers, checked to be what `note_writers` writes; raises
    ValueError when it is not."""
    notes = json.loads(text)
    if not isinstance(notes, dict):
        raise ValueError("not a note of writers")
    for target, noted in notes.items():
        if target not in FILES or not isinstance(noted, dict):
            raise ValueError(f"not a memory file: {target!r}")
        for note in noted.values():
            if (not isinstance(note.get("chats"), list) or not isinstance(note.get("at"), int)
                    or not isinstance(note.get("out", 0), int)):
                raise ValueError("not a writer's note")
    return notes


def _write_writers(state_dir: Path, notes: dict) -> None:
    fresh = Path(state_dir) / (WRITERS + ".tmp")
    fresh.write_text(json.dumps(notes))
    os.replace(fresh, Path(state_dir) / WRITERS)

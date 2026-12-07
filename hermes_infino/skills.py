"""The team's shared skills: published to the team's `skills` table, and
loaded into every profile on the team as read-only `infino:<skill>` skills.

Hermes registers a plugin's skill from a SKILL.md on disk, at plugin load
(`ctx.register_skill(name, path, description)`). So at load the newest
version of each skill in the table is written under the profile's home
(`cache/infino/team-skills/<team>/<name>/SKILL.md`, a folder per platform and
team database) and registered from there; a skill gone from the table loses
its copy. A read that asked the platform before the read that last wrote the
copies (another process's: the gateway's and a CLI's share a profile, or
this process's refresh thread) has the older answer, and writes nothing: it
registers the copies as they are. A skill published later loads in the next
session. Hermes loads a plugin's skill only under a name of letters, digits,
`-` and `_`, so no other name is published.

Every Hermes start waits on this, so the platform gets LOAD_TIMEOUT_S; when
it does not answer, the copies written by the last load of the same team are
registered. A process that builds agents often (a gateway, which also serves
the CLI's sessions on Hermes 0.23.6) starts a thread after its first load
that re-reads the table every BACKGROUND_REFRESH_S and rewrites the copies;
while it runs, every agent built registers the copies at once. A skill
published loads in a session started about BACKGROUND_REFRESH_S plus two
reads after the publish (up to about 70 s when reads take the full
BACKGROUND_TIMEOUT_S), and no session waits for the platform. The thread
reads the profile's settings again each time, as the provider does, so it
always reads through the provider's current backend, and it stops once the
sign-in no longer names its team.

A team skill is text a teammate's agent wrote, loaded into every profile: its
description says who published it, so the model and the person see where it
came from, and INFINO_TEAM_SKILLS=off keeps a profile to its own skills.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Iterator, Optional

from . import config, tables
from .client import InfinoClient

try:  # Hermes's rule for the folders its skill scanners skip (archive, hub, backups)
    from agent.skill_utils import is_excluded_skill_path as _is_excluded_skill_path
except ImportError:  # pragma: no cover - only outside a Hermes install
    _is_excluded_skill_path = None

try:  # a thread that runs under its spawner's context: the profile's home override and secret scope
    from agent.memory_provider import spawn_context_thread as _spawn_context_thread
except ImportError:  # pragma: no cover - only outside a Hermes install
    _spawn_context_thread = None

logger = logging.getLogger(__name__)

# Where the team's skills are written under the profile's home.
CACHE_DIR = Path("cache") / "infino" / "team-skills"
# Hex characters of the hash naming each team's folder under CACHE_DIR.
TEAM_KEY_CHARS = 16
# Beside each cached SKILL.md: its description, who published it, and when a
# load wrote it (nanoseconds, WRITTEN_KEY).
ABOUT_FILE = "infino.json"
WRITTEN_KEY = "written_ns"
# Beside each team's folder of copies, the file a load locks while it removes
# and writes copies, so that no load reads another's copy half written.
LOCK_SUFFIX = ".lock"
# Beside each team's folder of copies: when (nanoseconds) the newest read
# that wrote them asked the platform. A read that asked before has the older
# answer, removals included, so it writes nothing.
ASKED_SUFFIX = ".asked"
# Hermes's skill names: what `register_skill` accepts.
SKILL_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
# Seconds the load waits on the platform before the session starts with the
# copies the last load wrote.
LOAD_TIMEOUT_S = 2.0
# The most skill rows read at load.
MAX_SKILL_ROWS = 2_000
# What a read of the skills takes, and the small part the refresh thread asks
# first: it reads the whole rows only when that part changed.
SKILL_COLUMNS = "name, description, content, author, created_ms"
SKILL_STAMP_COLUMNS = "name, created_ms"
# Seconds a load's copies stand for the next one in the same process: a
# gateway loads the plugin for every agent it builds, and the team's skills
# do not change that fast.
REFRESH_S = 300.0
# The largest SKILL.md that may be published (characters).
MAX_SKILL_CHARS = 200_000

# Seconds between reads of the team's skills by a process's refresh thread,
# started after its first load: agent builds reuse the copies (REFRESH_S), and
# the copies are at most this old. How long such a read may wait on the
# platform: no session waits on it.
BACKGROUND_REFRESH_S = 30.0
BACKGROUND_TIMEOUT_S = 20.0
# The most a load waits for another process (or the refresh thread) holding
# the copies' lock: past it the session starts with the copies as they are.
LOCK_WAIT_S = 2.0
# How often a bounded wait for the lock tries it again.
LOCK_RETRY_S = 0.05

# When each profile home last read the team's skills, in this process.
_loaded_at: dict[str, float] = {}
# The refresh thread of each profile home's copies, in this process.
_refreshers: dict[str, threading.Thread] = {}
_refresh_lock = threading.Lock()
# What each refresh thread last wrote the copies from (SKILL_STAMP_COLUMNS of
# every row), by the folder of copies.
_stamps: dict[Path, list] = {}


def latest(rows: list[dict]) -> dict[str, dict]:
    """The newest row of each valid skill name."""
    out: dict[str, dict] = {}
    for r in rows:
        name = str(r.get("name") or "")
        if not SKILL_NAME.match(name) or not r.get("content"):
            continue
        if name not in out or int(r.get("created_ms") or 0) > int(out[name].get("created_ms") or 0):
            out[name] = r
    return out


def described(description: str, author: str) -> str:
    """A team skill's description, saying who published it."""
    by = f"(team skill published by {author})" if author else "(team skill)"
    return f"{description} {by}".strip()


def cache_root(settings: config.Settings, home: Optional[Path] = None) -> Path:
    """Where the copies of the team's skills are written: a folder for each
    platform and team database, so a profile that moves to another team never
    loads the last one's skills from their copies."""
    team = f"{settings.url.rstrip('/')}/{settings.team_database}"
    return (home or settings.home) / CACHE_DIR / hashlib.sha256(team.encode()).hexdigest()[:TEAM_KEY_CHARS]


def register_team_skills(ctx, settings: Optional[config.Settings] = None, home: Optional[Path] = None) -> list[str]:
    """Write the team's skills under the profile's home and register each; the
    names registered. Never raises: a platform that does not answer in time
    starts the session with the last load's copies. Without an account there
    is no team: the only published skills are this profile's own, which
    Hermes already loads."""
    settings = settings or config.load(home)
    if not settings.signed_in or not settings.team_skills:
        return []
    root = cache_root(settings, home)
    key = str(root.resolve())
    if _refreshing(key) or time.monotonic() - _loaded_at.get(key, -REFRESH_S) < REFRESH_S:
        return _register_cached(ctx, root)
    asked_ns = time.time_ns()  # a copy written after this is from an answer newer than this load's
    try:
        rows = _read_rows(settings, LOAD_TIMEOUT_S)
    except Exception as e:  # no answer in time, or no skills table yet
        logger.info("infino: team skills read from the last load's copies: %s", e)
        return _register_cached(ctx, root)
    _loaded_at[key] = time.monotonic()
    _start_refresher(home, root, key)
    registered: list[str] = []
    try:
        _write_copies(ctx, root, latest(rows), asked_ns, registered)
        return registered
    except OSError as e:  # the folder cannot be locked or read: the copies there stand
        logger.info("infino: team skills' copies could not be updated: %s", e)
        return registered or _register_cached(ctx, root)


def _read_rows(settings: config.Settings, timeout_s: float, columns: str = SKILL_COLUMNS) -> list[dict]:
    """The team's skill rows (`columns` of each), newest first; raises when the
    platform does not answer within `timeout_s`, or has no skills table yet.
    Asked through a client of its own, never the profile's shared backend: the
    refresh thread may hold settings the provider has moved on from (a key
    changed in a scoped .env), and building a backend for them would retire
    the provider's (backend.for_settings)."""
    client = InfinoClient(settings.api_key, settings.url, timeout=timeout_s, retries=0)
    return client.query_sql(settings.team_database,
                            f"SELECT {columns} FROM {tables.SKILLS} ORDER BY created_ms DESC LIMIT {MAX_SKILL_ROWS}")


def _write_copies(ctx, root: Path, newest: dict[str, dict], asked_ns: int, registered: list[str]) -> None:
    """Write `newest` (latest()) as the team's copies under `root`, and
    register each with `ctx` (None: write only), appending the names
    registered to `registered`. A read that asked (`asked_ns`) before the one
    that last wrote the copies (ASKED_SUFFIX) writes nothing, removals
    included, and registers the copies as they are: its answer is the older
    one. A copy is replaced whole (os.replace), so Hermes, which reads a skill
    by its path, never sees one half written, and one that has not changed is
    left. Raises OSError when the folder cannot be locked or read."""
    with _locked(root, LOCK_WAIT_S):
        if _newest_asked(root) > asked_ns:
            if ctx is not None:
                registered.extend(_register_cached(ctx, root))
            return
        # A skill the table no longer has must not load from its copy next time.
        for copy in root.iterdir() if root.is_dir() else []:
            if copy.name not in newest:
                shutil.rmtree(copy, ignore_errors=True)
        for name, row in sorted(newest.items()):
            try:
                path = root / name / "SKILL.md"
                about = {"description": str(row.get("description") or ""), "author": str(row.get("author") or "")}
                if not _same_copy(path, str(row["content"]), about):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    _replace(path, str(row["content"]))
                    _replace(path.parent / ABOUT_FILE, json.dumps({**about, WRITTEN_KEY: time.time_ns()}))
                if ctx is not None:
                    ctx.register_skill(name, path, described(about["description"], about["author"]))
                    registered.append(name)
            except Exception as e:
                logger.info("infino: team skill %s %s: %s", name,
                            "not registered" if ctx is not None else "copy not written", e)
        _replace(root.with_suffix(ASKED_SUFFIX), str(asked_ns))


def _newest_asked(root: Path) -> int:
    """When the read that last wrote the copies under `root` asked the
    platform (ASKED_SUFFIX); 0 when none says (no read has written them), or
    when it says a time still ahead of this clock: no read on it asked then
    (the clock was stepped back since), and a marker trusted that way would
    stop every write until the clock caught up."""
    try:
        asked = int(root.with_suffix(ASKED_SUFFIX).read_text().strip() or 0)
    except (OSError, ValueError):
        return 0
    return asked if asked <= time.time_ns() else 0


def _same_copy(path: Path, content: str, about: dict) -> bool:
    """Whether the copy at `path` already holds `content` and `about`."""
    try:
        held = json.loads((path.parent / ABOUT_FILE).read_text())
        return (path.read_text() == content and held.get("description") == about["description"]
                and held.get("author") == about["author"])
    except (OSError, ValueError, AttributeError):
        return False


def _replace(path: Path, text: str) -> None:
    """Write `text` to `path` whole: to a file beside it, then moved over it."""
    fresh = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fresh.write_text(text)
    os.replace(fresh, path)


def _refreshing(key: str) -> bool:
    """Whether this process's refresh thread keeps the copies of `key` current."""
    running = _refreshers.get(key)
    return running is not None and running.is_alive()


def _start_refresher(home: Optional[Path], root: Path, key: str) -> None:
    """Start the thread that re-reads the team's skills every
    BACKGROUND_REFRESH_S, once per profile home and process. The next agent
    built gets the copies it writes."""
    with _refresh_lock:
        if _refreshing(key):
            return
        # Under the load's context, as Hermes asks of a plugin's background
        # jobs: a profile a gateway serves under a home override reads its own
        # home and secrets from this thread too, so `root` is the same here.
        loop = partial(_refresh_loop, home, root, key)
        thread = (_spawn_context_thread(loop, name="infino-team-skills") if _spawn_context_thread is not None
                  else threading.Thread(target=loop, name="infino-team-skills", daemon=True))
        _refreshers[key] = thread
    thread.start()


def _refresh_loop(home: Optional[Path], root: Path, key: str) -> None:
    """Re-read every BACKGROUND_REFRESH_S while this thread is the one for
    `key` (one that is no longer, after a reset, stops), and while the
    sign-in still names the team whose copies `root` holds."""
    def mine() -> bool:
        return _refreshers.get(key) is threading.current_thread()

    while mine():
        time.sleep(BACKGROUND_REFRESH_S)
        if mine() and not _refresh(home, root):
            with _refresh_lock:
                if mine():
                    del _refreshers[key]
                    _loaded_at.pop(key, None)
            return


def _refresh(home: Optional[Path], root: Path) -> bool:
    """Read the team's skills again and rewrite the copies under `root`;
    False when the sign-in no longer reads into `root` (signed out, team
    skills off, another team or platform), and the thread stops. The settings
    are read again each time, as the provider reads them, so the read goes
    through the provider's current backend: a stale sign-in would build a
    backend of its own and retire the provider's (backend.for_settings)."""
    try:
        settings = config.load(home)
    except Exception as e:  # unreadable for now: the next read tries again
        logger.info("infino: team skills: could not read the settings: %s", e)
        return True
    if not settings.signed_in or not settings.team_skills or cache_root(settings, home) != root:
        return False
    asked_ns = time.time_ns()
    try:
        # Names and times first, a few bytes a skill: the whole rows, up to
        # MAX_SKILL_ROWS skills' text, only when a skill was published or
        # removed since this thread last wrote the copies.
        stamp = sorted((str(r.get("name")), int(r.get("created_ms") or 0))
                       for r in _read_rows(settings, BACKGROUND_TIMEOUT_S, SKILL_STAMP_COLUMNS))
        if stamp == _stamps.get(root):
            return True
        _write_copies(None, root, latest(_read_rows(settings, BACKGROUND_TIMEOUT_S)), asked_ns, [])
        _stamps[root] = stamp
    except Exception as e:  # the copies there stand; the next read tries again
        logger.info("infino: team skills could not be read again in the background: %s", e)
    return True


@contextmanager
def _locked(root: Path, wait_s: float) -> Iterator[None]:
    """Hold the lock beside `root` (LOCK_SUFFIX) while the block runs, waiting
    at most `wait_s` for another holder; TimeoutError (an OSError) past it."""
    root.parent.mkdir(parents=True, exist_ok=True)
    with open(root.with_suffix(LOCK_SUFFIX), "a") as f:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"the team skills' copies are locked by another process ({root})") from None
                time.sleep(LOCK_RETRY_S)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _register_cached(ctx, root: Path) -> list[str]:
    """Register the copies a previous load wrote; the names registered."""
    registered = []
    for path in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
        name = path.parent.name
        if not SKILL_NAME.match(name):
            continue
        try:
            about = json.loads((path.parent / ABOUT_FILE).read_text())
        except (OSError, ValueError):
            about = {"description": description_of(path.read_text()), "author": ""}
        try:
            ctx.register_skill(name, path, described(str(about.get("description") or ""), str(about.get("author") or "")))
            registered.append(name)
        except Exception as e:
            logger.info("infino: team skill %s not registered: %s", name, e)
    return registered


def _frontmatter_field(skill_md: str, field: str) -> str:
    """The `field:` of a SKILL.md's frontmatter, or empty."""
    m = re.search(r"^---\s*\n(.*?)\n---", skill_md, re.S)
    if not m:
        return ""
    d = re.search(rf"^{field}:\s*(.+)$", m.group(1), re.M)
    return d.group(1).strip().strip("\"'") if d else ""


def description_of(skill_md: str) -> str:
    """The `description:` of a SKILL.md's frontmatter, or empty."""
    return _frontmatter_field(skill_md, "description")


def skill_row(name: str, skill_md: str, author: str, profile: str) -> dict:
    """The row that publishes a skill to the team. A name Hermes would not
    load a plugin's skill under (its own skill tool takes dots too) raises
    ValueError: published, it would load in no profile."""
    if not SKILL_NAME.match(name):
        raise ValueError(f"'{name}' cannot be a team skill's name: Hermes loads a plugin's skill only under a "
                         "name of letters, digits, '-' and '_'. Rename the skill to publish it.")
    return {
        "name": name,
        "description": description_of(skill_md),
        "content": skill_md,
        "author": author,
        "profile": profile,
        "created_ms": int(time.time() * 1000),
    }


def find_local_skill(name: str, home: Optional[Path] = None) -> Optional[Path]:
    """The profile's own SKILL.md for `name`, wherever under `skills/` it sits:
    the skill skills_list shows by that name (its frontmatter's `name`, else
    its folder's), else the one in a folder of that name. A SKILL.md in a
    folder Hermes's own scanners skip (the curator's `.archive`, a hub's
    cache, backups) is not the skill, and is never found."""
    root = (home or config.home()) / "skills"
    found = [p for p in sorted(root.rglob("SKILL.md")) if not _skipped(p, root)] if root.is_dir() else []
    for path in found:
        if (_frontmatter_field(_read_skill(path), "name") or path.parent.name) == name:
            return path
    return next((path for path in found if path.parent.name == name), None)


def _skipped(path: Path, root: Path) -> bool:
    """Whether Hermes's skill scanners skip `path`, a SKILL.md under `root`."""
    return _is_excluded_skill_path is not None and _is_excluded_skill_path(path.relative_to(root), root=root)


def _read_skill(path: Path) -> str:
    """A SKILL.md's text; empty when it cannot be read (it is then known by its folder)."""
    try:
        return path.read_text()
    except (OSError, UnicodeDecodeError):
        return ""

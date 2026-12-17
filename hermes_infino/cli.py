"""`hermes infino ...`: sign in and out, see where things stand, catch the
cloud up.

    hermes infino status    local or signed in; rows here; how far the cloud is
    hermes infino login     sign in with an Infino account (or make one), or
                            with a key; then push everything kept here
    hermes infino logout    sign out, and revoke the key the sign-in made
    hermes infino rotate    replace the sign-in's key, staying signed in
    hermes infino sync      push what the cloud does not have yet, now
    hermes infino mcp       the Infino tools' server; Hermes starts it from
                            `mcp_servers.infino` (not a command for people)

Signing in uploads this machine's memories, conversations (tool results
included), traces and skills, and from then on everything new. So `login`
asks first, at the terminal. It never makes an account unless the person at
the terminal chooses to. A key someone gave you (`--api-key-file`) may be
agreed to with `--yes`, since that person chose to hand it over.

Signed in with an email and password, `login` mints a key of its own for
this machine, named `hermes-<host>`, that reaches only the team database and
the person's personal database, and saves it. `logout` and `rotate` sign in
the same way to revoke or replace it: the platform's key routes take a
person's session, never a key.

What is personal (personal memory, and the conversations and traces of
personal profiles and scheduled jobs) goes to a personal database. Signed in
with an account, it is named after the team and the person, so every machine
the person signs in on finds the same one. Signed in with a key, `login`
makes a new one unless one is named (`--personal-database`); with
`--no-personal-database` there is none. When it cannot be made, the sign-in
goes on without one and what is personal stays on this machine.

The config block and the environment take precedence over a sign-in
(config.py). So `login` names the team and personal database they set, and
refuses, before anything is created or sent, a URL, team database, personal
database or key they set otherwise, naming the variable and where it is set.

Everything printed is wrapped to the terminal's width ($COLUMNS, else the
terminal's own, else 80 columns).

Hermes imports this module to build its command line for every command, so
the engine and the model are imported only inside the commands that use them.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import os
import secrets
import shutil
import socket
import sys
import textwrap
import time
import urllib.error
from http.client import HTTPException
from json import JSONDecodeError
from pathlib import Path
from typing import Optional

from . import config
from .client import (DEFAULT_URL, SIGN_IN_CAPABILITIES, Console, InfinoClient, InfinoError, exact_databases,
                     key_id_of, request_trial)
from .tables import MEMORY, OutdatedTable

# Which rows of a team table a sign-in uploads to the team, as a WHERE clause:
# an older version kept personal memory in the team's `memory`, which moves to
# the personal tables before anything is pushed (Backend._move_personal_memory).
TEAM_ROWS = {MEMORY: "WHERE scope IS NULL OR scope <> 'personal'"}
# The team database a new account registers when none is named.
DEFAULT_DATABASE = "hermes-team"
# The platform's answers to a free-account request that refuse it: it gives
# out none (or has no such route), or this network already had one.
NO_FREE_ACCOUNTS = (404, 501)
FREE_ACCOUNT_TAKEN = 409
# The platform's answers to a password sign-in: a wrong email or password; no
# password sign-in here; too many failed attempts for the address.
WRONG_PASSWORD = 401
NO_PASSWORDS = 404
TOO_MANY_TRIES = 429
# What minting a key answers when the account's free period is over, and when
# the person's role may hold no key (a viewer).
PAYMENT_REQUIRED = 402
FORBIDDEN = 403
# What a sign-up answers: made now (a platform that takes addresses on trust),
# a mail is on its way, and the address has an account already.
SIGNED_UP = 201
MAIL_SENT = 202
HAS_ACCOUNT = 409
# What a rotation answers for a key that was rotated out already.
ALREADY_ROTATED = 409
# How many times a wrong password is asked again.
PASSWORD_TRIES = 3
# Seconds `login` and `sync` keep catching up while rows are still arriving.
CATCH_UP_S = 60.0
# A personal database's name: `<team><PERSONAL_PART><hex>`.
PERSONAL_PART = "-personal-"
# Random bytes in a new one's name (hex: twice as many characters), and hex
# characters of the person's id in an account's. The latter is taken as it
# exists already, unchecked, so it must not collide: 32 (128 bits), where 8
# (32 bits) let two ids share one database (user-20491 and user-32057 do).
PERSONAL_RANDOM_BYTES = 4
PERSONAL_ID_CHARS = 32
# What a key `login` mints is named: `hermes-<host>`.
KEY_NAME_PREFIX = "hermes-"
# Seconds `status` waits for the cloud to say how it searches memory.
STATUS_TIMEOUT_S = 10.0
# The longest database name the platform takes.
MAX_DATABASE_NAME = 128
# What a platform URL starts with (any case).
URL_SCHEMES = ("https://", "http://")
# What each setting a sign-in holds is, as a refusal names it.
SETTING_NAMES = {config.URL_ENV: "the platform", config.TEAM_DB_ENV: "the team database",
                 config.PERSONAL_DB_ENV: "the personal database"}
# What `status` lines up its values at.
LABEL_WIDTH = 17
TABLE_WIDTH = 14
# The narrowest width output is wrapped to, however narrow the terminal says.
MIN_WIDTH = 40
# How to have a personal database without signing in again: name one, and the
# sync makes it (tables.ensure_all), or takes one of that name as it is. A
# running Hermes read its environment when it started.
ADD_PERSONAL_DATABASE = (f"To have a personal database without signing in again, name one that is yours alone: "
                         f"`hermes config set {config.PERSONAL_DB_ENV} <name>`. The next sync makes it (a database "
                         f"of that name that exists already is used as it is), and a running Hermes uses it once it "
                         f"restarts.")
# The sign-in's field listing the ids of keys `rotate` replaced but left
# working through the platform's grace window.
REPLACED_KEYS = "replaced_key_ids"
# How a running Hermes restarts its Infino tools, which take the key only as
# they start (the MCP server reads INFINO_API_KEY once).
RESTART_HERMES = "`hermes gateway restart`, then open chats again"
# What a refusal before anything happened ends with.
NOTHING_SENT = "Nothing was created or sent."
# The commands that change the sign-in, one at a time per profile
# (config.sign_in_lock).
SIGN_IN_ACTIONS = ("login", "logout", "rotate")


def register_cli(parser: argparse.ArgumentParser) -> None:
    # Hermes builds this parser with argparse's raw formatter, which prints the
    # plugin's one-line description unwrapped (230-odd columns); the default
    # formatter wraps it, like every other line, to the terminal's width. Short
    # metavars keep the usage lines, which argparse cannot break, within 60.
    parser.formatter_class = argparse.HelpFormatter
    sub = parser.add_subparsers(dest="infino_action", metavar="ACTION")
    sub.add_parser("status", help="local or signed in, and how far behind the cloud is")
    login = sub.add_parser("login", help="sign in to Infino, then push this machine's memory, conversations, "
                                         "traces and skills")
    login.add_argument("--url", default="", metavar="URL",
                       help=f"the Infino platform's URL, for a private VPC or on-premises deployment "
                            f"(default {DEFAULT_URL})")
    login.add_argument("--email", default="", metavar="EMAIL",
                       help="sign in with this Infino account (asks for its password)")
    login.add_argument("--new-account", action="store_true", help="create a new Infino account")
    login.add_argument("--api-key-file", default="", metavar="FILE",
                       help="sign in with the API key in this file (the key alone, on one line)")
    login.add_argument("--team-database", default="", metavar="DB",
                       help=f"the team's database (default {DEFAULT_DATABASE})")
    login.add_argument("--personal-database", default="", metavar="DB",
                       help="your personal database, made if it is missing")
    login.add_argument("--no-personal-database", action="store_true",
                       help="no personal database: what is personal stays on this machine")
    login.add_argument("--yes", action="store_true", help="agree to the upload when using --api-key-file")
    logout = sub.add_parser("logout", help="sign out of Infino, and revoke the key the sign-in made")
    logout.add_argument("--email", default="", metavar="EMAIL",
                        help="the account to revoke the key with (asks for its password)")
    logout.add_argument("--keep-key", action="store_true", help="sign out here, and leave the key working")
    rotate = sub.add_parser("rotate", help="replace this profile's Infino API key with a new one")
    rotate.add_argument("--email", default="", metavar="EMAIL",
                        help="the account the key is of (asks for its password)")
    rotate.add_argument("--now", action="store_true",
                        help="revoke the old key now, not after the platform's grace window")
    sub.add_parser("sync", help="push what the cloud does not have yet")
    sub.add_parser("mcp", help="the Infino tools' MCP server, which Hermes starts (mcp_servers.infino)")


def infino_command(args: argparse.Namespace) -> int:
    action = getattr(args, "infino_action", None) or "status"
    commands = {"status": _status, "login": _login, "logout": _logout, "rotate": _rotate, "sync": _sync,
                "mcp": _mcp}
    try:
        if action in SIGN_IN_ACTIONS:
            with config.sign_in_lock(on_wait=_waiting_for_another):
                return commands[action](args)
        return commands[action](args)
    except InfinoError as e:
        say(f"infino: the platform refused: {e}", err=True)
    except OutdatedTable as e:
        say(f"infino: {e}", err=True)
    except urllib.error.URLError as e:
        say(f"infino: could not reach the platform: {e.reason}", err=True)
    except TimeoutError as e:  # the request with no answer, or the wait that ran out, by name
        say(f"infino: {e or 'the platform did not answer in time'}", err=True)
    except (ConnectionError, HTTPException) as e:  # a connection dropped before any answer
        say(f"infino: could not reach the platform: {e}", err=True)
    except JSONDecodeError:  # a proxy's page, say
        say("infino: the URL did not answer as the Infino platform does (its answer is not JSON): check the "
            "URL, and any proxy on the way", err=True)
    except KeyboardInterrupt:
        say("\ninfino: stopped.", err=True)
    return 1


def _waiting_for_another() -> None:
    say("Waiting for another `hermes infino login`, `logout` or `rotate` in this profile to finish ...", err=True)


# -- output -------------------------------------------------------------------

def width() -> int:
    """The columns output is wrapped to: $COLUMNS, else the terminal's, else 80."""
    return max(MIN_WIDTH, shutil.get_terminal_size((80, 24)).columns)


def wrap(text: str, hang: Optional[int] = None) -> str:
    """`text` wrapped to `width()`. Each line is a paragraph, kept at its own
    indent; a list item's (`- `) lines go on under its text, and `hang` sets
    where every continued line starts instead. Nothing is broken inside a
    word, so a long path or URL stays whole (and may run past the edge)."""
    columns = width()
    out = []
    for line in text.split("\n"):
        body = line.lstrip(" ")
        if not body:
            out.append("")
            continue
        lead = len(line) - len(body)
        more = hang if hang is not None else lead + (2 if body.startswith("- ") else 0)
        out.extend(textwrap.wrap(body, width=columns, initial_indent=" " * lead, subsequent_indent=" " * more,
                                 break_long_words=False, break_on_hyphens=False) or [""])
    return "\n".join(out)


def say(text: str = "", *, hang: Optional[int] = None, err: bool = False) -> None:
    print(wrap(text, hang), file=sys.stderr if err else sys.stdout, flush=True)


def field(label: str, value: str, indent: int = 0) -> None:
    """One `status` line: `label`, then `value` lined up after it."""
    at = LABEL_WIDTH if not indent else indent + TABLE_WIDTH + 1
    say(f"{' ' * indent}{label:<{at - indent - 1}} {value}", hang=at)


# -- status -------------------------------------------------------------------

def _status(args) -> int:
    from .backend import Backend
    from . import mcp_launch, tables

    settings = config.load()
    b = Backend(settings)
    for label, store, names in (("local database", b.local, tables.ALL),
                                ("personal", b.personal, tables.PERSONAL)):
        field(label, str(store.path))
        try:
            have = set(store.list_tables())
            for t in names:
                n = store.query_sql(f"SELECT count(*) AS n FROM {t}")[0]["n"] if t in have else 0
                field(t, f"{n} rows", indent=3)
        except Exception as e:
            say(f"   unreadable: {e}", hang=6)
    try:
        if b.local.has_vectors():
            vectors = "on (local model)"
        elif settings.signed_in:
            vectors = "off (signed in: recall searches the cloud)"
        else:  # local mode: the provider makes them when Hermes starts
            vectors = "not made yet (Hermes makes them when it starts)"
        field("memory vectors", vectors, indent=3)
    except Exception:
        pass
    # An install from before the tools moved to the Infino MCP server: the
    # launcher stops with this reason, which Hermes shows only in its log.
    tools_env = {**os.environ, **config.tools_env(settings.mcp_server, settings.home)}
    if tools_env.get(mcp_launch.OLD_SERVER_ENV) and not tools_env.get(mcp_launch.SERVER_ENV):
        field("tools", f"not started: {mcp_launch.no_server(tools_env)}")
    if not settings.signed_in:
        field("signed in", "no - everything stays on this machine (`hermes infino login` to sign in)")
        return 0
    field("signed in", f"{settings.url} / {settings.team_database}"
          + (f" (personal: {settings.personal_database})" if settings.personal_database else "")
          + f", from the {settings.source}")
    reach = config.personal_reach(settings)
    if reach:
        field("key", f"reaches too much: {reach}")
    search = _cloud_memory_search(settings)
    field("memory search", search, indent=3)
    marks = b.mirror.marks()
    # Only asked of a cloud that answered just now, and has the tables.
    embedded_here: dict[tuple[str, str], bool] = {}
    ask_cloud = not search.startswith(("unknown", "not known"))
    for src in b.mirror.sources():
        try:
            behind = src.store.count_after(src.table, marks.get(src.mark), int(time.time() * 1000))
        except Exception:
            behind = "?"
        # With the model downloaded, rows behind wait for the cloud (`last
        # sync` says why), not for the model.
        waits = (ask_cloud and isinstance(behind, int) and behind > 0
                 and _embedded_here(b, src.database, src.table, embedded_here) and not _model_cached())
        field(src.table, f"{behind} rows not in {src.database} yet"
              + (" (they wait for the local model: below)" if waits else ""), indent=3)
    if any(embedded_here.values()):
        field("local model", _local_model_state(), indent=3)
    if not settings.personal_database:
        say("   personal memory stays on this machine, as do personal conversations and traces "
            "(no personal database)", hang=6)
    if b.mirror.last_error():
        field("last sync", f"stopped: {b.mirror.last_error()}")
    refused = _refused(b)
    if refused:
        field("refused", f"{refused}; they stay here")
    return 0


def _embedded_here(b, database: str, table: str, seen: dict[tuple[str, str], bool]) -> bool:
    """Whether this machine embeds the rows of cloud `database.table` before
    they go up (tables.LOCAL_EMBEDDING_COLUMN), asked of the cloud once per
    table; False when it cannot say."""
    from . import tables

    key = (database, table)
    if key not in seen:
        try:
            seen[key] = tables.LOCAL_EMBEDDING_COLUMN in b.mirror.client.column_names(database, table)
        except Exception:
            seen[key] = False
    return seen[key]


def _model_cached() -> bool:
    from . import embed

    return embed.cached()


def _local_model_state() -> str:
    """What `status` says of the local model, where rows wait for it: a
    `status` process never loads it, so whether it is downloaded is what can
    be told."""
    from . import embed

    if embed.cached():
        # Downloaded, rows behind wait for the next sync, not for the model
        # (`last sync` says why one stopped).
        return ("downloaded: rows not in the cloud yet go with the next sync, or `hermes infino sync` sends them "
                "now, and says why when they cannot go")
    return (f"not downloaded yet ({embed.MODEL}, about 90 MB): `hermes infino sync` downloads it and sends the "
            "waiting rows; if it cannot, it says why")


def _cloud_memory_search(settings) -> str:
    """How the cloud searches the team's `memory`, as `status` says it. The
    platform fills an embedding column only for an account it gives
    embeddings to; for any other, `memory` is made with one this machine
    fills (tables.ensure_all). Only the cloud knows which, so this asks it;
    `status` still answers when the cloud cannot."""
    from . import tables

    try:
        client = InfinoClient(settings.api_key, settings.url, timeout=STATUS_TIMEOUT_S, retries=0)
        if tables.MEMORY not in client.list_tables(settings.team_database):
            return "not known yet (the first sync makes the table)"
        names = client.column_names(settings.team_database, tables.MEMORY)
    except InfinoError as e:
        if e.status == 404:
            return "not known yet (the first sync makes the table)"
        return f"unknown (the platform refused: {e})"
    except (OSError, HTTPException, JSONDecodeError) as e:
        return f"unknown (could not reach the platform: {e})"
    if tables.EMBEDDING_COLUMN in names:
        return "keyword and vector (the cloud embeds memories)"
    if tables.LOCAL_EMBEDDING_COLUMN in names:
        return ("keyword and vector (this machine embeds memories: the platform gave this account no embeddings "
                "when the table was made)")
    return ("keyword only: the table was made without an embedding column, so recall matches a memory's words, "
            "not its meaning")


def _refused(b) -> str:
    """The rows the cloud refused outright, as `status` and `sync` say it;
    "" when there are none."""
    from .mirror import REFUSED_FILE

    n = b.mirror.refused()
    if not n:
        return ""
    return f"{n} rows the cloud would not take (listed in {config.state_dir(b.settings.home) / REFUSED_FILE})"


# -- asking at the terminal ---------------------------------------------------

def _at_terminal() -> bool:
    return sys.stdin.isatty()


def _prompt(question: str) -> str:
    """`question` wrapped, keeping the space it ends with."""
    bare = question.rstrip()
    return wrap(bare) + question[len(bare):]


def _input(question: str) -> str:
    try:
        return input(_prompt(question)).strip()
    except EOFError:
        return ""


def _ask(question: str) -> bool:
    return _input(question).lower() in ("y", "yes")


def _secret(question: str) -> str:
    """What the person types, exactly: a password may begin or end with a
    space."""
    try:
        return getpass.getpass(_prompt(question))
    except EOFError:
        return ""


def _choose(url: str) -> Optional[str]:
    """How the person signs in, as they choose it: "account" or "new"; None
    when they give no answer it takes."""
    say(f"How do you want to sign in to Infino ({url})?")
    say("  1  Log in with an existing Infino account")
    say("  2  Create a new Infino account")
    for _ in range(PASSWORD_TRIES):
        answer = _input("Choose 1 or 2 [1]: ")
        if answer in ("", "1"):
            return "account"
        if answer == "2":
            return "new"
    say(f"infino: no choice made. {NOTHING_SENT}", err=True)
    return None


# -- keys and accounts --------------------------------------------------------

def key_name() -> str:
    """What a key this machine's sign-in mints is named: `hermes-<host>`."""
    host = socket.gethostname().split(".")[0] or "host"
    return KEY_NAME_PREFIX + host


def _read_key_file(path: str) -> str:
    """The key in `path`, which holds the key alone (surrounding whitespace
    aside). Raises ValueError, never quoting the file, for one that holds
    anything else."""
    key = Path(path).expanduser().read_text().strip()
    if not key:
        raise ValueError("the file is empty")
    if any(c.isspace() for c in key) or key[0] in "{[\"'" or "=" in key:
        raise ValueError("it must hold the API key alone, on one line, with nothing around it (no quotes, "
                         "no `INFINO_API_KEY=`, no JSON)")
    return key


def _personal_name_of(team: str, person: str) -> str:
    """The personal database of a person signed in with an account: the team's
    name, then a part made from the person's id, so every machine they sign
    in on names the same one and nobody else's sign-in does."""
    part = hashlib.sha256(person.encode()).hexdigest()[:PERSONAL_ID_CHARS]
    return team[:MAX_DATABASE_NAME - len(PERSONAL_PART) - len(part)] + PERSONAL_PART + part


def _new_personal_name(team: str) -> str:
    """A new personal database's name: the team's, then a random part, within
    the platform's length."""
    token = secrets.token_hex(PERSONAL_RANDOM_BYTES)
    return team[:MAX_DATABASE_NAME - len(PERSONAL_PART) - len(token)] + PERSONAL_PART + token


def _account_session(console: Console, email: str) -> Optional[str]:
    """Sign `console` in with `email` (asked for when "") and a password asked
    for at the terminal; the email signed in with, or None when it could not
    be (said why)."""
    if not email:
        email = _input("Email: ")
    if not email:
        say(f"infino: no email given. {NOTHING_SENT}", err=True)
        return None
    for attempt in range(PASSWORD_TRIES):
        password = _secret("Password: ")
        try:
            console.sign_in(email, password)
            return email
        except InfinoError as e:
            if e.status == WRONG_PASSWORD and attempt + 1 < PASSWORD_TRIES:
                say("That email and password did not match. Try again.", err=True)
                continue
            if e.status == WRONG_PASSWORD:
                say("infino: that email and password did not match.", err=True)
            elif e.status == NO_PASSWORDS:
                say("infino: this platform takes no password sign-in.", err=True)
            elif e.status == TOO_MANY_TRIES:
                say("infino: too many failed attempts for that address; wait a few minutes and try again.",
                    err=True)
            else:
                raise
            say("If you sign in to Infino with Google or GitHub, make an API key in the Infino console instead "
                "(see the setup guide: https://github.com/infino-ai/hermes-infino/blob/main/docs/account.md), "
                "save it to a file, and run `hermes infino login --api-key-file <that file>`.", err=True)
            return None
    return None


def _create_account(console: Console, email: str) -> Optional[str]:
    """Make an account with the person, by email; the email to sign in with
    once it is made, or None when it was not (said why). A platform that
    verifies addresses mails a link where the password is chosen."""
    if not email:
        email = _input("Email for the new account: ")
    if not email:
        say(f"infino: no email given. {NOTHING_SENT}", err=True)
        return None
    password = None
    password_config = console.auth_config().get("password") or {}
    if not password_config.get("verify_email", True):
        password = _secret("Choose a password: ")
        if _secret("The same password again: ") != password:
            say(f"infino: the two passwords differ. {NOTHING_SENT}", err=True)
            return None
    try:
        made = console.sign_up(email, password)
    except InfinoError as e:
        if e.status != HAS_ACCOUNT:
            raise
        say(f"{email} has an Infino account already: sign in with it.")
        return email
    if made == SIGNED_UP and password is not None:
        console.sign_in(email, password)
        return email
    if made == MAIL_SENT:
        say(f"Infino sent a link to {email}. Open it and choose a password; then come back here.")
        _input("Press Enter once your password is set (Ctrl-C to stop): ")
    return email


def _mint(console: Console, team: str, personal: Optional[str]) -> Optional[str]:
    """A key of the signed-in account, named for this machine, that reaches the
    team database and the personal one alone; None when the platform would
    not make one (said why)."""
    pattern = exact_databases(team, personal or "")
    try:
        return console.mint_key(key_name(), SIGN_IN_CAPABILITIES, pattern)
    except InfinoError as e:
        if e.status == PAYMENT_REQUIRED:
            say(f"infino: the platform made no key: {e.message}. Add a payment method in the Infino console, "
                "then run `hermes infino login` again.", err=True)
        elif e.status == FORBIDDEN:
            say(f"infino: the platform made no key: {e.message}. Ask an admin of your Infino organization for a "
                "member's role, or for a key.", err=True)
        else:
            raise
        return None


# -- login --------------------------------------------------------------------

def _answers_others(reasons: list[str]) -> str:
    """Why this profile counts as answering others, in a sentence."""
    return (f"This profile answers people other than you ({', '.join(reasons)}), and its agent can read any key "
            "kept on this machine.")


def _personal_destination(personal: Optional[str], others: Optional[list[str]] = None) -> str:
    """Where what is personal goes, in the upload notice's words: `personal`
    is the database named, "" for the person's own, None for none; `others`,
    why the profile answers others, which keeps it from having one."""
    if personal is None and others:
        return (f"nowhere: it stays on this machine, since this profile answers people other than you "
                f"({', '.join(others)}) and its key reaches the team database alone")
    if personal is None:
        return "nowhere: it stays on this machine (--no-personal-database)"
    if personal:
        return f"your personal database '{personal}'"
    return "a personal database of your own"


def _upload_notice(url: str, database: str, counts: dict, new_account: bool,
                   personal: str = "a personal database of your own") -> str:
    kept = ", ".join(f"{n} {t}" for t, n in counts.items()) or "nothing yet"
    return "\n".join([
        f"Signing in {'creates an Infino account on' if new_account else 'connects this profile to'} {url} "
        f"and uploads to the database '{database}':",
        f"  - everything kept on this machine so far ({kept}), except personal memory and the conversations "
        f"and traces of personal profiles and scheduled jobs, which go only to {personal};",
        "  - and from then on, every memory, conversation (tool calls and their results included), trace and "
        "published skill this profile writes.",
        "It stays on this machine too.",
    ])


def _personal_database(client: InfinoClient, personal: Optional[str], team: str, new: bool) -> Optional[str]:
    """The personal database this sign-in uses, ready in the cloud: `personal`
    (made if missing). With `new`, a new one, never one that exists already
    (it could be anyone's). None with none wanted (`personal` None), or when
    it cannot be made, for any reason (refused, unreachable, timed out): what
    is personal then stays on this machine, and the sign-in, saved already,
    goes on, rather than naming a personal database whose rows would never
    go."""
    if personal is None:
        return None
    try:
        if new:
            client.create_database(personal)
        else:
            client.ensure_database(personal)
    except Exception as e:
        say(f"No personal database: '{personal}' could not be made ({e}). Personal memory, and the "
            f"conversations and traces of personal profiles and scheduled jobs, stay on this machine. "
            f"{ADD_PERSONAL_DATABASE}", err=True)
        return None
    return personal


def _overridden(outside: dict, signing_in: dict, server: str) -> str:
    """Why the sign-in would not be the settings in effect: the first of
    `signing_in` ({setting: what the sign-in would hold}) that `outside`
    (config.overrides: set in the config block or the environment, which takes
    precedence over a sign-in) holds otherwise; "" when there is none. A
    personal database is None when none is wanted, "" for one the sign-in
    picks, and a key "" when the sign-in is to make it. The refusal names the
    variable and where it is set: that is where it is changed."""
    for name, (value, where, variable) in outside.items():
        wanted = signing_in[name]
        if wanted == value or (name == config.URL_ENV and wanted == value.rstrip("/")):
            continue
        place = (f"the `env` block of mcp_servers.{server} in the config" if where == config.FROM_CONFIG
                 else "this profile's environment (its .env)")
        if name == config.KEY_ENV:  # never printed: it is a secret
            return (f"{variable} is set in {place}, and a key set there is used instead of a sign-in's, so the key "
                    f"this sign-in would save would never be used. Remove {variable} there, or sign in with that "
                    "key.")
        instead = "none" if wanted is None else "one this sign-in picks" if not wanted else f"'{wanted}'"
        return (f"{variable} is '{value}' in {place}, and a value set there is used instead of a sign-in's, so "
                f"{SETTING_NAMES[name]} would be '{value}', not {instead}. Change or remove {variable} there, or sign "
                "in with that value.")
    return ""


def _local_counts() -> dict:
    """Rows kept on this machine that a sign-in uploads to the team (what is
    personal goes only to a personal database, so it is not counted here)."""
    from .local import LocalStore
    from . import tables

    store = LocalStore.under(config.state_dir())
    try:
        names = set(store.list_tables())
        return {t: store.query_sql(f"SELECT count(*) AS n FROM {t} {TEAM_ROWS.get(t, '')}")[0]["n"]
                for t in tables.ALL if t in names}
    except Exception:
        return {}


def _signed_in_already(current: config.Settings) -> int:
    say(f"Already signed in: {current.url} / {current.team_database}, from the {current.source}.")
    reach = config.personal_reach(current)
    if reach:
        say(f"infino: {reach}", err=True)
        return 1
    if _key_from_sign_in(current):
        say("`hermes infino status` shows how far behind the cloud is, `hermes infino rotate` replaces the key, "
            "and `hermes infino logout` signs out.")
    else:
        say(f"The `env` block of mcp_servers.{current.mcp_server} in the config, and the environment, take "
            "precedence over a sign-in: change a setting there to change it.")
    if not current.personal_database:
        say(ADD_PERSONAL_DATABASE)
    return 0


def _how(args, url: str) -> Optional[tuple[str, str]]:
    """How this sign-in goes: ("key", the key), ("account", an email or ""),
    or ("new", an email or ""); None when it cannot (said why)."""
    if args.api_key_file:
        try:
            return "key", _read_key_file(args.api_key_file)
        except (OSError, ValueError) as e:
            say(f"infino: cannot use the key file {args.api_key_file}: {e}. {NOTHING_SENT}", err=True)
            return None
    if not _at_terminal():
        say("infino: there is no terminal to ask on, so nothing was created or sent. Run `hermes infino login` "
            "from a terminal, or sign in with a key: `hermes infino login --api-key-file KEY --team-database "
            "TEAM --yes`.", err=True)
        return None
    if args.new_account:
        return "new", args.email
    if args.email:
        return "account", args.email
    chosen = _choose(url)
    if chosen is None:
        return None
    if chosen == "new":
        return "new", ""
    email = _input("Email (leave it empty to paste an API key instead): ")
    if email:
        return "account", email
    key = _secret("API key: ").strip()
    if not key:
        say(f"infino: no key given. {NOTHING_SENT}", err=True)
        return None
    return "key", key


def _login(args) -> int:
    current = config.load()
    if current.signed_in:
        return _signed_in_already(current)
    url = (args.url or current.url or DEFAULT_URL).rstrip("/")
    if not url.lower().startswith(URL_SCHEMES):
        say(f"infino: the platform URL '{url}' does not start with https:// (or http://). {NOTHING_SENT}",
            err=True)
        return 1
    how = _how(args, url)
    if how is None:
        return 1
    method, given = how
    api_key = given if method == "key" else ""  # an account's is minted below
    # The team and personal database the profile already names, so the
    # notice, the key and the rows all name the same ones.
    database = args.team_database or current.team_database or DEFAULT_DATABASE
    outside = config.overrides(team_database=database)
    named = outside.get(config.PERSONAL_DB_ENV, ("",))[0]
    personal = None if args.no_personal_database else (args.personal_database or named or "")
    # A profile that answers others holds a key to the team database alone:
    # its agent works for whoever writes to it, and can read any key here.
    others = config.answers_others(current)
    if others and (args.personal_database or named):
        say(f"infino: {_answers_others(others)} So a key it holds must reach no personal database, and "
            f"{'--personal-database' if args.personal_database else config.PERSONAL_DB_ENV} cannot name one. Keep "
            f"your personal memory on a profile only you talk to. {NOTHING_SENT}", err=True)
        return 1
    if others:
        personal = None
    overridden = _overridden(outside, {config.KEY_ENV: api_key, config.URL_ENV: url, config.TEAM_DB_ENV: database,
                                       config.PERSONAL_DB_ENV: personal}, current.mcp_server)
    if overridden:
        say(f"infino: {overridden} {NOTHING_SENT}", err=True)
        return 1
    if personal and personal == database:  # from --personal-database: a set one is never the team's (overrides)
        say(f"infino: '{database}' is the team database, so --personal-database cannot name it: what is personal "
            f"would go into the team's tables. Name another, or leave it out and one is made. {NOTHING_SENT}",
            err=True)
        return 1
    say(_upload_notice(url, database, _local_counts(), method == "new", _personal_destination(personal, others)))
    if not (method == "key" and args.yes):
        if not _at_terminal():
            say("There is no terminal to ask on, so nothing was created or sent. Run `hermes infino login` "
                "from a terminal, or add --yes.", err=True)
            return 1
        if not _ask("Sign in and upload? [y/N] "):
            say("Nothing was created or sent. Everything stays on this machine.")
            return 0

    console = Console(url)
    creds: dict = {"url": url, "team_database": database}
    new_personal = False
    if method == "key":
        client = InfinoClient(api_key, url)
        reachable = client.list_databases()  # the key works before anything is stored
        beyond = sorted(set(reachable) - {database})
        if others and beyond:
            say(f"infino: {_answers_others(others)} This key also reaches {', '.join(repr(d) for d in beyond)}, "
                f"which its agent could then read with it. Make a key in the Infino console that reaches "
                f"'{database}' alone, and sign in with that. {NOTHING_SENT}", err=True)
            return 1
        client.ensure_database(database)
        if personal == "":
            # The personal database this key signed in with last time, when it
            # still reaches it; else a new one. Another key may be another
            # person's, so it never gets this one's (config.PERSONAL_NOTE_FILE).
            noted = config.remembered_personal(url, database, key_id_of(api_key))
            if noted and noted in reachable:
                personal = noted
            else:
                personal, new_personal = _new_personal_name(database), True
    else:
        if method == "new":
            if not console.password_offered():
                return _free_account(url, database, personal)
            email = _create_account(console, given)
            if email is None:
                return 1
            if not console.session:
                email = _account_session(console, email)
        else:
            email = _account_session(console, given)
        if email is None:
            return 1
        if personal == "":
            me = console.whoami()
            personal = _personal_name_of(database, str(me.get("user_id") or me.get("email") or email))
        minted = _mint(console, database, personal)
        if minted is None:
            return 1
        api_key = minted
        creds.update(email=email, key_name=key_name())
        if personal:
            # Saved with the key, which reaches it alone: should a request
            # below fail, the profile still names it, and `sync` makes it.
            creds["personal_database"] = personal
    # Saved before anything else can fail: the platform gives a key only once.
    creds.update(api_key=api_key, consented_at_ms=int(time.time() * 1000))
    path = config.write_credentials(creds)
    if method != "key":
        say(f"Made the API key {key_name()}: it reaches '{database}'"
            + (f" and '{personal}'" if personal else "") + " alone.")
    say(f"Signed in; the key is in {path} (owner-only).")
    if method != "key":
        InfinoClient(api_key, url).ensure_database(database)
    return _finish_sign_in(creds, api_key, url, personal, new_personal, note=method == "key")


def _free_account(url: str, database: str, personal: Optional[str]) -> int:
    """A new account where the platform takes no email and password: a trial
    account, on a platform that gives them out."""
    try:
        trial = request_trial(url, database)
    except InfinoError as e:
        if e.status not in (*NO_FREE_ACCOUNTS, FREE_ACCOUNT_TAKEN):
            raise
        why = ("makes no accounts from here" if e.status in NO_FREE_ACCOUNTS
               else "already gave this network its trial account")
        say(f"{url} {why}, so no account was created and nothing was sent. Create an account in the Infino "
            "console, then run `hermes infino login` again.", err=True)
        return 1
    api_key, database = str(trial["api_key"]), str(trial.get("database") or database)
    creds = {"url": url, "api_key": api_key, "team_database": database, "consented_at_ms": int(time.time() * 1000)}
    path = config.write_credentials(creds)
    credit = trial.get("credit_cents")
    say("Created a trial account" + (f" with ${int(credit) / 100:.2f} of credit" if credit else "") + ".")
    if trial.get("console_url"):
        say(f"   manage it at {trial['console_url']}")
    say(f"Signed in; the key is in {path} (owner-only). The platform gives this key only once: keep that file.")
    if personal == "":
        return _finish_sign_in(creds, api_key, url, _new_personal_name(database), True)
    return _finish_sign_in(creds, api_key, url, personal, False)


def _finish_sign_in(creds: dict, api_key: str, url: str, personal: Optional[str], new_personal: bool,
                    note: bool = False) -> int:
    """`note`: a sign-in with a key file, whose personal database is noted for
    the key's next sign-in (config.PERSONAL_NOTE_FILE). A password sign-in
    names its database from the account, so it neither reads nor writes one."""
    made = _personal_database(InfinoClient(api_key, url), personal, creds["team_database"], new_personal)
    if made:
        creds["personal_database"] = made
        config.write_credentials(creds)
        if note:
            config.remember_personal(url, creds["team_database"], key_id_of(api_key), made)
        say(f"Your personal database is '{made}'.")
    elif creds.pop("personal_database", None):  # saved with the key, and could not be made
        config.write_credentials(creds)
    status = _catch_up(config.load())
    # The launcher picks the database when Hermes starts the tool server, and a
    # running Hermes (its gateway) keeps the one it started.
    say("A running Hermes moves recall and writes to the cloud within half a minute. Its Infino tools read "
        "the cloud once Hermes restarts; until then they read this machine's copy, which has everything too.")
    return status


# -- logout and rotate --------------------------------------------------------

def _key_from_sign_in(current: config.Settings) -> bool:
    """Whether the key in use comes from the sign-in: neither the config block
    nor the environment sets one. A key set there takes precedence even when it
    is the sign-in's own, so changing or removing the sign-in's would not
    change the key in use."""
    return bool(current.api_key) and config.KEY_ENV not in config.overrides(current.home)


def _sign_in_only(current: config.Settings, what: str) -> bool:
    """Whether the key in use is the sign-in's, which `logout` and `rotate`
    act on; says why not when it is not."""
    if current.signed_in and _key_from_sign_in(current):
        return True
    if not current.signed_in:
        say("Not signed in: everything stays on this machine.")
    else:
        say(f"infino: the key in use is set in the `env` block of mcp_servers.{current.mcp_server} in the "
            f"config, or in this profile's environment (its .env), not by `hermes infino login`, so there is "
            f"nothing to {what} here: change it where it is set.", err=True)
    return False


def _logout(args) -> int:
    current = config.load()
    if not _sign_in_only(current, "sign out of"):
        return 0 if not current.signed_in else 1
    creds = config.read_credentials()
    key_id = key_id_of(current.api_key)
    name = creds.get("key_name") or "the key"
    revoke = False
    if not args.keep_key and key_id and _at_terminal():
        if creds.get("key_name"):  # one `login` made for this machine: revoking it is the default
            revoke = bool(args.email) or _ask_yes(
                f"Revoke {name} on the platform too, so it no longer works? This asks for your Infino password. "
                "[Y/n] ")
        else:  # a key someone gave you may be in use elsewhere too
            revoke = _ask_no(
                "Revoke this key on the platform too? It was not made by `hermes infino login`, so it may be in "
                "use elsewhere, and revoking it stops it there too. This asks for your Infino password. [y/N] ")
    if revoke:
        console = Console(current.url)
        if _account_session(console, args.email or creds.get("email", "")) is None:
            say("Still signed in. To sign out and leave the key working, run `hermes infino logout --keep-key`.",
                err=True)
            return 1
        try:
            console.revoke_key(key_id)
            say(f"Revoked {name}: it stops working within a minute.")
        except InfinoError as e:
            if e.status != 404:
                raise
            # Revoked already, or a key of another account: either way not known to be dead.
            say(f"{name} was not found under this account: it was revoked already, or it belongs to another "
                "account. Check it in the Infino console.", err=True)
            revoke = False
        # Whatever became of the current key (a logout stopped part way revoked it
        # already): the sign-in stays saved until the keys it replaced are revoked.
        _revoke_replaced(console, creds)
    config.remove_credentials()
    say(f"Signed out of {current.url}. What this machine keeps stays here ({config.state_dir()}), and anything "
        "not in the cloud yet goes up when you sign in again. A running Hermes keeps everything on this machine "
        "within half a minute.")
    if not revoke and key_id:
        say("The key still works on the platform: revoke it in the Infino console, or sign in again and out with "
            "`hermes infino logout`.")
        # Revoking them asks for the password, which --keep-key and a logout
        # with no terminal do without; they expire with their grace window.
        replaced = len(creds.get(REPLACED_KEYS, []))
        if replaced:
            say(f"So {'do' if replaced > 1 else 'does'} the {replaced} key{'s' if replaced > 1 else ''} `rotate` "
                "replaced here, until the platform's grace window ends (within a day); the Infino console "
                "revokes them sooner.")
    return 0


def _revoke_replaced(console: Console, creds: dict) -> None:
    """Revoke the keys `rotate` replaced here that still work out their grace
    window, so a logout that revokes leaves no key of this sign-in working.
    One gone already (expired, or revoked in the console) is fine. A logout
    that keeps the key (--keep-key, or no terminal to ask the password on)
    keeps these too, and says so: they expire within a day."""
    replaced = creds.get(REPLACED_KEYS, [])
    for old_id in replaced:
        try:
            console.revoke_key(old_id)
        except InfinoError as e:
            if e.status != 404:
                raise
    if replaced:
        say(f"Revoked the key{'s' if len(replaced) > 1 else ''} `rotate` replaced, which "
            f"{'were' if len(replaced) > 1 else 'was'} still in the platform's grace window.")


def _ask_yes(question: str) -> bool:
    answer = _input(question).lower()
    return answer in ("", "y", "yes")


def _ask_no(question: str) -> bool:
    """A yes/no question whose default (an empty answer) is no."""
    return _input(question).lower() in ("y", "yes")


def _rotate(args) -> int:
    current = config.load()
    if not _sign_in_only(current, "rotate"):
        return 0 if not current.signed_in else 1
    key_id = key_id_of(current.api_key)
    if not key_id:
        say("infino: the saved key is not of the shape the platform rotates (inf_<id>_<secret>). Make a new key "
            "in the Infino console, then sign out and in again with it.", err=True)
        return 1
    if not _at_terminal():
        say("infino: rotating asks for your Infino password, and there is no terminal to ask on.", err=True)
        return 1
    creds = config.read_credentials()
    console = Console(current.url)
    if _account_session(console, args.email or creds.get("email", "")) is None:
        say("The key was not rotated.", err=True)
        return 1
    try:
        new_key = console.rotate_key(key_id)
    except InfinoError as e:
        if e.status != ALREADY_ROTATED:
            raise
        say("infino: this key was rotated already, and its replacement is not the one saved here. Sign out "
            "(`hermes infino logout`) and in again.", err=True)
        return 1
    creds["api_key"] = new_key
    # The old key works a day longer: `logout` revokes it with the current one. With --now it
    # is kept until revoked below, so a revoke that fails is still left for `logout`.
    creds[REPLACED_KEYS] = [*creds.get(REPLACED_KEYS, []), key_id]
    config.write_credentials(creds)
    # The new key keeps the old one's personal database, where the old one had a note to keep.
    noted = config.remembered_personal(current.url, creds["team_database"], key_id)
    if noted:
        config.remember_personal(current.url, creds["team_database"], key_id_of(new_key), noted)
    say(f"Rotated {creds.get('key_name') or 'the key'}: the new key is in {config.credentials_path()}, with the "
        "same name and reach. A running Hermes's memory and recall use it within half a minute; its Infino "
        f"tools, which read the key once, when they start, use it once Hermes restarts ({RESTART_HERMES}).")
    if args.now:
        console.revoke_key(key_id)
        creds[REPLACED_KEYS].remove(key_id)
        if not creds[REPLACED_KEYS]:
            del creds[REPLACED_KEYS]
        config.write_credentials(creds)
        say("The old key is revoked: it stops working within a minute, and so do the Infino tools of a running "
            f"Hermes until it restarts ({RESTART_HERMES}).")
    else:
        say("The old key keeps working for a day (the platform's grace window), then expires: restart Hermes "
            f"within the day ({RESTART_HERMES}) so its Infino tools keep working. `hermes infino rotate --now` "
            "revokes it at once instead.")
    return 0


# -- mcp ----------------------------------------------------------------------

def _mcp(args) -> int:
    """Become the Infino MCP server, in Hermes's own environment (mcp_launch.py)."""
    from . import local, mcp_launch

    mcp_launch.launch(config, local)
    return 0  # not reached: launch execs the server


# -- sync ---------------------------------------------------------------------

def _sync(args) -> int:
    settings = config.load()
    if not settings.signed_in:
        say("Not signed in: everything stays on this machine. `hermes infino login` signs in.")
        return 0
    return _catch_up(settings)


def _catch_up(settings: config.Settings) -> int:
    """Create the cloud tables, then push until nothing is left to push. A
    database whose tables cannot be made right (a personal database the key
    may not reach, say) holds up only its own rows: the other's are pushed,
    and the end says what was not, and why. Personal memory an older version
    kept in the team's local table moves to the person's own first
    (Backend.ensure_local), so none of it is pushed to the team."""
    from .backend import Backend
    from .mirror import SETTLE_MS

    b = Backend(settings)
    b.ensure_local()
    b.local.drop_vectors()
    b.personal.drop_vectors()
    try:
        b.mirror.ensure_cloud_tables()
    except Exception:
        if len(b.mirror.waiting()) == len(b.mirror.databases()):
            raise  # nothing can go anywhere: the platform's answer says why
        # The others go on; each database that failed is reported at the end.
    # Where the platform embeds nothing for the account, this machine embeds
    # those tables' rows before they go up. A Hermes session loads the model
    # in the background; this process would exit before that load ended, and
    # the rows would wait every time, so it loads it here, first.
    model_error: Optional[Exception] = None
    if b.mirror.embedded_here:
        from . import embed

        if embed.ready() is None:
            if not embed.cached():
                say("Downloading the embedding model this machine embeds the cloud's rows with "
                    f"({embed.MODEL}, about 90 MB, once)...")
            try:
                embed.load_now()
            except Exception as e:
                model_error = e

    pushed_now: dict[str, int] = {}

    def show(mark, n):
        pushed_now[mark] = n
        print(f"\r   {mark:<{TABLE_WIDTH}} {n} rows pushed"[:width()], end="", flush=True)

    deadline = time.monotonic() + CATCH_UP_S
    total = 0
    last_pass = False
    while True:
        pushed_now.clear()
        try:
            b.mirror.sync(wait=True, progress=show)
        except Exception as e:
            # A database out of reach was skipped, and the others' rows went
            # (sync raises a failed push before it); anything else stops here.
            if not any(e is why for why in b.mirror.waiting().values()):
                say(f"\nThe cloud stopped accepting rows: {e}\nThey are kept here; `hermes infino sync` resumes.",
                    err=True)
                return 1
        pushed = sum(pushed_now.values())
        total += pushed
        if last_pass:
            break
        # Rows from the last few seconds are left for the next pass; one more,
        # once they have settled, takes them.
        last_pass = not pushed or time.monotonic() > deadline
        time.sleep(SETTLE_MS / 1000)
    # What this sync did not send: the rows of a database out of reach; what
    # is personal, without a personal database; and the rows the cloud
    # refused outright.
    kept_here = []
    out_of_reach = b.mirror.waiting()
    for database, personal in b.mirror.databases():
        if database in out_of_reach:
            whose = "what is personal" if personal else "the team's rows"
            kept_here.append(f"{whose}: '{database}' could not be made ready ({out_of_reach[database]}); "
                             "`hermes infino sync` tries again")
    if not settings.personal_database:
        kept_here.append("what is personal: there is no personal database")
    refused = _refused(b)
    if refused:
        kept_here.append(refused)
    if model_error is not None:
        waiting = ", ".join(sorted({table for _, table in b.mirror.embedded_here}))
        kept_here.append(f"the rows of {waiting}: this machine embeds them before they go up, and the embedding "
                         f"model could not load ({model_error}); `hermes infino sync` tries again")
    if not kept_here:
        say(f"\nThe cloud has everything kept here ({total} rows pushed).")
        return 0
    say(f"\nThe cloud has everything kept here except what stays on this machine ({total} rows pushed):")
    for what in kept_here:
        say(f"   {what}", hang=6)
    return 1 if out_of_reach or model_error is not None else 0

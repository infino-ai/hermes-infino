"""A small client for the Infino platform's data API.

Only the routes the plugin uses: create a database and its tables, append
rows, recall memory, delete, and request a trial account; and the console's
routes `hermes infino login`, `logout` and `rotate` use with a person's
session (Console): sign in, sign up, and mint, rotate and revoke keys. The agent's own
retrieval is the Infino MCP server, not this. Standard library
only: the cloud needs nothing beyond Python itself.

Every append is a commit on the platform, and a table takes one write at a
time: a concurrent write gets 409 with `Retry-After`, and a database whose
workers are still starting gets 503 with `Retry-After`. The platform also limits
how many requests an account makes a second, and answers past it with 429 and
`Retry-After`; every client of one key shares that limit. All three are retried
here, with exponential backoff and jitter, never sooner than `Retry-After`, up
to `MAX_RETRY_WAIT_S`.
Many rows at once go by a platform load job instead (`load`), as the Infino
client's index sends a large write.
"""

from __future__ import annotations

import json
import logging
import random
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

DEFAULT_URL = "https://api.platform.infino.ws"
# This plugin's version, kept in step with pyproject.toml and plugin.yaml.
VERSION = "0.7.0"
# What every request names itself: a front that screens clients by their
# signature (Cloudflare's Browser Integrity Check) refuses urllib's default,
# `Python-urllib/3.x`, with a 403 before the platform sees the request.
USER_AGENT = f"hermes-infino/{VERSION}"

# Statuses a query_sql route answers when the deployment's engine or worker
# cannot run the statement's search relation, placeholder or WHERE. The
# search routes (/v1/hybrid_search, /v1/bm25_search) answer on those
# deployments as they did before, and a caller falls back to them.
QUERY_SQL_FALLBACK_STATUSES = (400, 404, 405, 501)
# Seconds to wait for one HTTP request.
REQUEST_TIMEOUT_S = 20.0
# Statuses that mean "try the identical request again later": a busy table
# (409), a request past the account's rate limit (429), workers still starting
# (503). None of them changed anything, so the same request is safe to send again.
RETRYABLE_STATUSES = (409, 429, 503)
# How many times a retryable request is reissued before giving up.
MAX_RETRIES = 5
# The first retry's longest wait; each later retry's doubles, up to MAX_RETRY_WAIT_S.
BACKOFF_BASE_S = 1.0
# Upper bound on any single wait, so a large Retry-After cannot stall a turn.
MAX_RETRY_WAIT_S = 10.0
# Seconds to wait for a load's rows file to upload.
UPLOAD_TIMEOUT_S = 300.0
# How often a load is asked how it stands, and how long it may take before the
# wait gives up on it (it goes on on the platform; the caller treats its rows
# as unsure).
LOAD_POLL_S = 2.0
LOAD_WAIT_S = 30 * 60.0
# A load's states while it may still write the table, and those of one whose
# rows landed. A `stopped` load may still write it too: the platform may
# offer it again, from where it stopped, until it is cancelled.
LIVE_LOAD_STATES = ("admitting", "pending", "running", "cancelling")
STOPPED_LOAD_STATE = "stopped"
LANDED_LOAD_STATES = ("succeeded", "synced")
# What the upload or load routes answer when this platform, or this key, takes
# no load of these rows: no such route (404, 405, 501), or a refusal of this
# upload or load (400, 403: an upload the platform does not accept from here,
# an account it gives no loads, a table of another shape). Nothing was loaded,
# and the rows go by appends.
NO_LOADS_STATUSES = (400, 403, 404, 405, 501)
# What a load's start answers while another load of the table is running.
LOAD_BUSY_STATUS = 409


class InfinoError(Exception):
    """A request the platform refused, with its status and message."""

    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


class LoadsUnsupported(InfinoError):
    """The platform takes no load of these rows from this key: its upload or
    load route is not there, or refused them. Nothing was loaded."""


class LoadBusy(InfinoError):
    """Another load of the table is running, so this one was not started."""


class LoadFailed(InfinoError):
    """A load ended without landing its rows. Some of them may be in the
    table: a load keeps what it committed before it failed."""


def _no_answer(method: str, path: str, timeout_s: float) -> TimeoutError:
    """The TimeoutError for a request that was sent and had no answer within
    `timeout_s`. It names the request (its query left out), so the route that
    was slow can be found in the platform's logs."""
    return TimeoutError(f"the platform did not answer {method} {path} within {timeout_s:g} s")


class InfinoClient:
    """One API key against one platform URL."""

    def __init__(self, api_key: str, url: str = DEFAULT_URL, timeout: float = REQUEST_TIMEOUT_S,
                 retries: int = MAX_RETRIES):
        self._api_key = api_key
        self._url = url.rstrip("/")
        self._timeout = timeout
        # A call whose caller waits on it (a recall before a turn) takes none:
        # a busy or starting database recalls nothing that once.
        self._retries = retries

    # -- databases and tables ------------------------------------------------

    def ensure_database(self, name: str) -> None:
        """Create the database unless it already exists. The list is read
        first, so one that exists is used without asking to create it."""
        if name in self.list_databases():
            return
        try:
            self.create_database(name)
        except InfinoError as e:
            if e.status != 409:
                raise

    def create_database(self, name: str) -> None:
        """Create a new database; a name the account has already answers 409."""
        self._request("POST", "/v1/databases", body={"name": name})

    def list_databases(self) -> list[str]:
        out = self._request("GET", "/v1/databases")
        if isinstance(out, dict):
            out = out.get("databases", out.get("data", []))
        return [d if isinstance(d, str) else d.get("name", "") for d in out or []]

    def ensure_table(self, database: str, table: str, schema: list[dict], indexes: dict) -> None:
        """Create the table unless it already exists.

        A 409 here is either "name exists" (terminal, and what we want) or
        "another catalog change was in flight" (transient). Checking the
        table list tells them apart.
        """
        if table in self.list_tables(database):
            return
        body = {"table_name": table, "schema": schema, "indexes": indexes}
        try:
            self._request("POST", f"/v1/create_table/{_q(database)}", body=body)
        except InfinoError as e:
            if e.status == 409 and table in self.list_tables(database):
                return
            raise

    def column_names(self, database: str, table: str) -> list[str]:
        """`POST /v1/schema/{db}`: the table's column names."""
        out = self._request("POST", f"/v1/schema/{_q(database)}", body={"table_name": table})
        fields = out.get("fields", out.get("schema", [])) if isinstance(out, dict) else out
        return [f.get("name", "") for f in fields or [] if isinstance(f, dict)]

    def add_columns(self, database: str, table: str, fields: list[dict]) -> None:
        """`POST /v1/schema/{db}` with a patch: add columns to an existing
        table (a key that may manage the database)."""
        self._request("POST", f"/v1/schema/{_q(database)}", body={"table_name": table, "patch": {"fields": fields}})

    def drop_table(self, database: str, table: str) -> None:
        self._request("POST", f"/v1/drop_table/{_q(database)}", body={"table_name": table})

    def list_tables(self, database: str) -> list[str]:
        out = self._request("POST", f"/v1/list_tables/{_q(database)}")
        if isinstance(out, dict):
            out = out.get("tables", out.get("data", []))
        return [t if isinstance(t, str) else t.get("name", "") for t in out or []]

    def table_cards(self, database: str, names: list[str], question: str) -> dict:
        """The cards of the tables of `names` that `question` needs, best
        first, as text in `cards` (JSON): the search behind the Infino tools'
        describe_columns."""
        return self._request("GET", f"/v1/table_card/{_q(database)}",
                             params={"tables": ",".join(names), "tier": "enriched", "question": question})

    # -- rows ----------------------------------------------------------------

    def append(self, database: str, table: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        self._request(
            "POST",
            f"/v1/append/{_q(database)}",
            params={"table": table},
            body={"data": rows},
        )

    def load(self, database: str, table: str, rows: list[dict[str, Any]], *,
             poll_s: Optional[float] = None, wait_s: Optional[float] = None) -> None:
        """Append rows by a platform load job, as the Infino client's index
        sends a large write: `upload`, `start_load`, then `wait_for_load`. The
        table keeps its columns and indexes, and its rows land as sent.
        Raises as those do."""
        if not rows:
            return
        prefix = self.upload(database, table, rows)
        self.start_load(database, table, prefix)
        self.wait_for_load(database, table, prefix, poll_s=poll_s, wait_s=wait_s)

    def upload(self, database: str, table: str, rows: list[dict[str, Any]]) -> str:
        """Upload rows for a load, as one NDJSON file, into the database's
        storage (`POST /v1/hydrate/{db}/uploads`, then a PUT to the session it
        opens, which carries no key); the upload's prefix, which names this
        load from then on. Raises LoadsUnsupported when either step is refused
        (NO_LOADS_STATUSES): nothing is loaded, and the rows go by appends."""
        data = "".join(json.dumps(r, default=str) + "\n" for r in rows).encode()
        name = f"{table}-{uuid.uuid4().hex}.ndjson"
        origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(self._url))
        try:
            opened = self._request("POST", f"/v1/hydrate/{_q(database)}/uploads",
                                   body={"origin": origin, "files": [{"name": name, "size": len(data)}]})
        except InfinoError as e:
            if e.status in NO_LOADS_STATUSES:
                raise LoadsUnsupported(e.status, e.message) from None
            raise
        files = opened.get("files") if isinstance(opened, dict) else None
        prefix = opened.get("prefix") if isinstance(opened, dict) else None
        if not isinstance(files, list) or len(files) != 1 or not isinstance(prefix, str) or not prefix.strip("/"):
            raise InfinoError(0, f"the platform opened {len(files) if isinstance(files, list) else 0} "
                                 "upload sessions for 1 file, or named no prefix")
        self._put(files[0]["url"], data)
        return prefix

    def start_load(self, database: str, table: str, prefix: str) -> None:
        """Load the upload at `prefix` into `table` with `if_exists: append`
        (`POST /v1/hydrate/{db}`). Raises LoadsUnsupported when the load is
        refused (NO_LOADS_STATUSES) and LoadBusy while another load of the
        table runs: neither started a load. Any other failure, an unanswered
        request among them, may have started it."""
        try:
            self._request("POST", f"/v1/hydrate/{_q(database)}", body={
                "table": table, "source": {"kind": "prefix", "prefix": prefix}, "format": "ndjson",
                "if_exists": "append"})
        except InfinoError as e:
            if e.status in NO_LOADS_STATUSES:
                raise LoadsUnsupported(e.status, e.message) from None
            if e.status == LOAD_BUSY_STATUS:
                raise LoadBusy(e.status, e.message) from None
            raise

    def load_state(self, database: str, table: str, prefix: str) -> Optional[str]:
        """Where the load of `table` from the upload at `prefix` stands, as
        the platform's record of it says (`GET /v1/hydrate/{db}?table=`); None
        when there is no record of it. A table keeps one load record, of
        whichever load came last, so a record of another upload (`is_load_of`)
        is none of this load: it has not been recorded yet, or it ended and
        another load's record replaced it."""
        try:
            record = self._request("GET", f"/v1/hydrate/{_q(database)}", params={"table": table})
        except InfinoError as e:
            if e.status != 404:
                raise
            return None
        if not isinstance(record, dict) or not is_load_of(record, prefix):
            return None
        return str(record.get("state") or "")

    def wait_for_load(self, database: str, table: str, prefix: str, *,
                      poll_s: Optional[float] = None, wait_s: Optional[float] = None) -> None:
        """Wait until the load of `table` from the upload at `prefix` has
        landed its rows, asking every `poll_s` (LOAD_POLL_S). No record of it
        yet is read again, as is one live or stopped (it may go on). Raises
        LoadFailed when it ended without landing them, and TimeoutError when
        it has not ended after `wait_s` (LOAD_WAIT_S): it goes on on the
        platform, and may land its rows yet."""
        poll_s = LOAD_POLL_S if poll_s is None else poll_s
        wait_s = LOAD_WAIT_S if wait_s is None else wait_s
        deadline = time.monotonic() + wait_s
        while True:
            state = self.load_state(database, table, prefix)
            if state in LANDED_LOAD_STATES:
                return
            if state is not None and state not in LIVE_LOAD_STATES and state != STOPPED_LOAD_STATE:
                raise LoadFailed(0, f"the load of {table} ended {state or 'with no state'}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"the load of {table} from {prefix} had not ended after {wait_s:.0f} s "
                                   f"({state or 'no record of it yet'})")
            time.sleep(poll_s)

    def cancel_load(self, database: str, table: str) -> None:
        """Cancel the table's load (`DELETE /v1/hydrate/{db}?table=`): a live
        one stops at its next commit, and a stopped one is not offered again."""
        self._request("DELETE", f"/v1/hydrate/{_q(database)}", params={"table": table})

    def _put(self, url: str, data: bytes) -> None:
        """PUT `data` to an upload session the platform opened; the session's
        URL is its credential, so no key goes with it. A refusal of it is
        LoadsUnsupported, as the session's opening would be."""
        req = urllib.request.Request(url, data=data, method="PUT", headers={"Content-Length": str(len(data)), "User-Agent": USER_AGENT})
        timeout_s = max(self._timeout, UPLOAD_TIMEOUT_S)
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                resp.read()
        except TimeoutError:
            raise _no_answer("PUT", "to an upload session", timeout_s) from None
        except urllib.error.HTTPError as e:
            message = e.read().decode("utf-8", "replace")
            if e.code in NO_LOADS_STATUSES:
                raise LoadsUnsupported(e.code, message) from None
            raise InfinoError(e.code, message) from None

    def delete(self, database: str, table: str, predicate: str) -> dict:
        return self._request(
            "POST",
            f"/v1/delete/{_q(database)}",
            params={"table": table, "predicate": predicate},
        )

    def hybrid_search(
        self,
        database: str,
        table: str,
        text: str,
        *,
        text_field: str,
        vector_field: str,
        k: int,
        projection: Optional[list[str]] = None,
        rerank: Optional[str] = None,
        vector: Optional[list[float]] = None,
    ) -> list[dict]:
        """BM25 and vector search fused; the server embeds `text` for the
        vector leg (`vector_text`), or with `vector`, the question already
        embedded, searches with that (`vector_query`: a column this machine
        fills, which the platform has no model for). With `rerank` (the
        question), the platform's triage pass grades a wider pool of the
        search's rows for it and the best `k` come back in the grader's order
        (see `_rerank`)."""
        body = {
            "table_name": table,
            "text_field": text_field,
            "text_query": text,
            "mode": "or",
            "vector_field": vector_field,
            **({"vector_query": list(vector)} if vector is not None else {"vector_text": text}),
            "k": k,
            "projection": projection,
            **_rerank(rerank, k),
        }
        return _rows(self._request("POST", f"/v1/hybrid_search/{_q(database)}", body=body, want_json=True))

    def bm25_search(
        self,
        database: str,
        table: str,
        text: str,
        *,
        field: str,
        k: int,
        projection: Optional[list[str]] = None,
        rerank: Optional[str] = None,
    ) -> list[dict]:
        """BM25 search; `rerank` as `hybrid_search` takes it."""
        body = {
            "table_name": table,
            "field_name": field,
            "query": text,
            "mode": "or",
            "k": k,
            "projection": projection,
            **_rerank(rerank, k),
        }
        return _rows(self._request("POST", f"/v1/bm25_search/{_q(database)}", body=body, want_json=True))

    def query_sql(self, database: str, sql: str, rerank: Optional[str] = None, k: int = 0) -> list[dict]:
        """One SQL statement; `rerank` (the question) has the platform's triage
        pass grade the statement's rows for it and keep the best `k`, as a
        search's `rerank` does."""
        return _rows(self._request("POST", f"/v1/query_sql/{_q(database)}",
                                   body={"query": sql, **_rerank(rerank, k)}, want_json=True))

    def query_sql_or_route(self, database: str, sql: str, *, rerank: Optional[str] = None, k: int = 0,
                           route: Callable[[], list[dict]]) -> list[dict]:
        """`query_sql`, or `route()` (the same search through the old search
        route) when this deployment cannot run the statement: an engine older
        than search relations in query_sql, or a worker that cannot grade
        (`rerank`) with it. A route that cannot answer either raises its own
        refusal, so a statement naming a missing field is not hidden.
        """
        try:
            return self.query_sql(database, sql, rerank=rerank, k=k)
        except InfinoError as e:
            if e.status not in QUERY_SQL_FALLBACK_STATUSES or (rerank and rerank_unavailable(e)):
                raise
            logger.info("infino: query_sql refused (%s); using the search route", e)
            return route()

    # -- transport -----------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        body: Optional[dict] = None,
        want_json: bool = True,
    ) -> Any:
        url = self._url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self._api_key}", "User-Agent": USER_AGENT}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if want_json:
            headers["Accept"] = "application/json"

        for attempt in range(self._retries + 1):
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else {}
            except TimeoutError:
                raise _no_answer(method, path, self._timeout) from None
            except urllib.error.HTTPError as e:
                message = e.read().decode("utf-8", "replace")
                if e.code in RETRYABLE_STATUSES and attempt < self._retries:
                    time.sleep(_retry_wait(attempt, e.headers.get("Retry-After")))
                    continue
                raise InfinoError(e.code, message) from None
        raise AssertionError("unreachable")


def request_trial(url: str, database: str, timeout: float = REQUEST_TIMEOUT_S) -> dict:
    """Ask the platform for a trial account: `POST /v1/trial`, the one route that
    answers without a key. Returns `api_key`, `database` (registered),
    `credit_cents` and `console_url`. Two refusals are ordinary: 501 (this
    platform offers no trial accounts) and 409 (this network already had one)."""
    req = urllib.request.Request(
        url.rstrip("/") + "/v1/trial", data=json.dumps({"database": database}).encode(), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise InfinoError(e.code, e.read().decode("utf-8", "replace")) from None
    if not isinstance(out, dict) or not out.get("api_key"):
        raise InfinoError(0, f"no api_key in the trial response: {str(out)[:200]}")
    return out


# -- the console's routes: a person's session, and the keys it mints ----------

# The cookie a password sign-in sets; its value is the session, which tooling
# sends back on SESSION_HEADER (a header needs no CSRF proof, a cookie does).
SESSION_COOKIE = "infino_session"
SESSION_HEADER = "X-Session-Token"
# An API key: `inf_<key id>_<secret>`. The key id names it on the key routes.
KEY_PREFIX = "inf"
# What a key a sign-in mints may do: read and write rows, and make its
# databases and their tables (the personal database, the team's tables on the
# first sync). `manage` is also what drops a table or a database.
SIGN_IN_CAPABILITIES = ("read", "write", "manage")
# The answer of a key route whose account changed under it: retried.
CONCURRENT_CHANGE = 412
# The answers of a platform that has no such route: not found, not allowed,
# not implemented.
NO_ROUTE = (404, 405, 501)
# The characters a database pattern must escape to name one database exactly.
_PATTERN_SPECIAL = set("\\.+*?()|[]{}^$")


def key_id_of(api_key: str) -> str:
    """The id of an Infino API key (`inf_<id>_<secret>`), which the key routes
    name it by; "" for a key of another shape."""
    parts = api_key.strip().split("_")
    if len(parts) == 3 and parts[0] == KEY_PREFIX and parts[1] and parts[2]:
        return parts[1]
    return ""


def exact_databases(*names: str) -> str:
    """A key's database pattern that matches exactly these databases. The
    platform anchors a pattern itself, so `a|b` matches `a` and `b` only."""
    return "|".join("".join("\\" + c if c in _PATTERN_SPECIAL else c for c in n) for n in names if n)


class Console:
    """The platform's console routes, which take a person's session instead
    of an API key: a password sign-in, a sign-up, and the account's keys
    (mint, list, rotate, revoke). `hermes infino login`, `logout` and
    `rotate` use them; the plugin's own traffic never does."""

    def __init__(self, url: str = DEFAULT_URL, timeout: float = REQUEST_TIMEOUT_S):
        self._url = url.rstrip("/")
        self._timeout = timeout
        self.session = ""

    def auth_config(self) -> dict:
        """Which ways of signing in the platform offers (no session needed)."""
        out = self._request("GET", "/v1/auth/config")[0]
        return out if isinstance(out, dict) else {}

    def password_offered(self) -> bool:
        """Whether this platform takes an email and password; False when it
        has no such route (an older platform answers 404). Any other refusal
        raises: a platform that failed to answer has said nothing either way."""
        try:
            password = self.auth_config().get("password")
        except InfinoError as e:
            if e.status in NO_ROUTE:
                return False
            raise
        return isinstance(password, dict) and bool(password.get("enabled"))

    def sign_in(self, email: str, password: str) -> None:
        """Sign in with an email and password; the session is kept on this
        object. 401: a wrong email or password; 404: not offered here; 429:
        too many failed attempts."""
        _, headers, _ = self._request("POST", "/v1/login/password", body={"email": email, "password": password})
        for header in headers.get_all("Set-Cookie") or []:
            name, _, rest = header.partition("=")
            if name.strip() == SESSION_COOKIE:
                self.session = rest.split(";", 1)[0].strip()
        if not self.session:
            raise InfinoError(0, "the platform signed you in but sent no session")

    def sign_up(self, email: str, password: Optional[str] = None) -> int:
        """Ask for a new account for `email`. 202: a mail with a link is on
        its way (the password is chosen there); 201: the account was made
        with `password` (a platform that does not verify addresses)."""
        body: dict = {"email": email}
        if password is not None:
            body["password"] = password
        return self._request("POST", "/v1/signup", body=body)[2]

    def whoami(self) -> dict:
        out = self._request("GET", "/v1/whoami")[0]
        return out if isinstance(out, dict) else {}

    def mint_key(self, name: str, capabilities: tuple[str, ...], db_pattern: str) -> str:
        out = self._request("POST", "/v1/keys", body={"name": name, "capabilities": list(capabilities),
                                                       "db_pattern": db_pattern})[0]
        return str(out["api_key"])

    def keys(self) -> list[dict]:
        out = self._request("GET", "/v1/keys")[0]
        return list(out.get("keys", [])) if isinstance(out, dict) else []

    def rotate_key(self, key_id: str) -> str:
        """A new key with the old one's name and reach; the old one keeps
        working for the platform's grace window (a day), then expires."""
        out = self._request("POST", f"/v1/keys/{_q(key_id)}/rotate")[0]
        return str(out["api_key"])

    def revoke_key(self, key_id: str) -> None:
        self._request("DELETE", f"/v1/keys/{_q(key_id)}")

    def _request(self, method: str, path: str, body: Optional[dict] = None) -> tuple[Any, Any, int]:
        """(the JSON answer, its headers, its status); a refusal raises
        InfinoError with the platform's message."""
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self.session:
            headers[SESSION_HEADER] = self.session
        for attempt in range(MAX_RETRIES + 1):
            req = urllib.request.Request(self._url + path, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    raw = resp.read()
                    return (json.loads(raw) if raw else {}), resp.headers, resp.status
            except TimeoutError:
                raise _no_answer(method, path, self._timeout) from None
            except urllib.error.HTTPError as e:
                message = e.read().decode("utf-8", "replace")
                try:
                    message = str(json.loads(message).get("error") or message)
                except (ValueError, AttributeError):
                    pass
                if e.code == CONCURRENT_CHANGE and attempt < MAX_RETRIES:
                    time.sleep(_retry_wait(attempt, e.headers.get("Retry-After")))
                    continue
                raise InfinoError(e.code, message) from None
        raise AssertionError("unreachable")


def is_load_of(record: dict, prefix: str) -> bool:
    """Whether a load record is of the load from the upload at `prefix`: its
    request's source prefix ends with it, trailing slashes aside (the platform
    may store it resolved under the database's root). A record that names no
    prefix is of no upload this client made."""
    request = record.get("request")
    source = request.get("source") if isinstance(request, dict) else None
    named = source.get("prefix") if isinstance(source, dict) else None
    wanted = prefix.rstrip("/")
    return isinstance(named, str) and bool(wanted) and named.rstrip("/").endswith(wanted)


def _q(segment: str) -> str:
    return urllib.parse.quote(segment, safe="")


def _retry_wait(attempt: int, header: Optional[str]) -> float:
    """Seconds to wait before retry `attempt + 1`. The longest wait doubles with
    each retry (exponential backoff), and the wait is drawn from its upper half
    (jitter): clients refused together, such as jobs sharing one key's rate
    limit, then come back at different times instead of all at once again. It is
    never shorter than the server's `Retry-After`, and never longer than
    MAX_RETRY_WAIT_S."""
    ceiling = min(BACKOFF_BASE_S * 2 ** attempt, MAX_RETRY_WAIT_S)
    wait = max(random.uniform(ceiling / 2, ceiling), _retry_after(header))
    return min(wait, MAX_RETRY_WAIT_S)


def _retry_after(header: Optional[str]) -> float:
    """The server's `Retry-After` in seconds; 0 when it gives none or none that
    is a number of seconds."""
    try:
        wait = float(header) if header else 0.0
    except ValueError:
        wait = 0.0
    return max(0.0, wait)


def _rerank(question: Optional[str], k: int) -> dict:
    """The `rerank` a search names to have its rows graded for `question` by
    the platform's triage pass, the pass the ask loop ranks with: the search
    fetches the deployment's triage pool, the grader scores each row for the
    question, and the best `k` come back, best first. A deployment that runs
    no triage pass refuses it (`RERANK_UNAVAILABLE_STATUSES`). Nothing to add
    without a question."""
    if not question:
        return {}
    return {"rerank": {"question": question, "k": k}}


# The statuses a search with `rerank` answers on a deployment that cannot
# grade: 501 from a gateway without the triage pass; 400 from a worker built
# without it (its message says "rerank is not available"), or from one older
# than the field, whose request type refuses it as an unknown field.
RERANK_UNAVAILABLE_STATUSES = (400, 501)
RERANK_UNAVAILABLE_WORDS = ("rerank is not available", "unknown field `rerank`")


def rerank_unavailable(error: "InfinoError") -> bool:
    """Whether a search's refusal says the deployment cannot rerank at all,
    rather than that this one request failed."""
    message = error.message.lower()
    return error.status == 501 or (error.status in RERANK_UNAVAILABLE_STATUSES
                                   and any(words in message for words in RERANK_UNAVAILABLE_WORDS))


def _rows(out: Any) -> list[dict]:
    """Search responses come back as `{"data": [...]}` when asked for JSON,
    and as `{"rows": [...], "rerank": {...}}` with a `rerank`."""
    if isinstance(out, dict):
        out = out.get("rows", out.get("data", []))
    return list(out or [])

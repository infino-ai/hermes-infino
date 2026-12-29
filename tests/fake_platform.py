"""An in-process stand-in for the Infino data API, for unit tests.

It keeps rows in memory and answers the routes the plugin calls, with the
same status codes the platform documents (409 with Retry-After on a busy
table, 400 for a hybrid search the deployment cannot embed, 403 for an
embedding column an account cannot have, 400 for one a deployment with no
embedding server cannot, 404 for a delete in a database or table that does
not exist, 413 for an append a busy worker's memory budget cannot take). A
caller's own vector column (`{"type": "vector", "dim": n}`) takes rows only
with a vector of its width, and is searched only with one (`vector_query`):
the platform embeds text only for an embedding column.
Search is a naive keyword match:
these tests check the plugin's logic, not ranking. The real platform is
exercised by the end-to-end test on a Hermes install.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# What the platform answers (400) for a create_table declaring an embedding
# column on a deployment with no embedding server: the embedding library's
# words for a JSON schema field, which the worker passes through.
NO_EMBEDDING_SERVER = ('schema field "embedding" of type "embedding" needs an embedding server, and this '
                       'deployment has none configured')
# What a worker answers (413, plain text) for an append its connection's memory
# budget cannot take while other queries fill it: the engine's OverBudget error
# ("over budget: ...") under the worker's "<operation> error: " (the platform's
# worker/src/error.rs, classify_infino and ConnectionError::Engine).
OVER_BUDGET = "append error: over budget: the connection's memory budget is spent"
# Rows a reranked search reads before grading: the deployment's triage pool.
RERANK_POOL = 1_000
# How many pieces an answer is sent in when the platform trickles (`trickle_s`).
TRICKLE_PIECES = 10
# The routes that take a person's session (X-Session-Token), not an API key.
CONSOLE_ROUTES = ("/v1/auth/", "/v1/login", "/v1/signup", "/v1/whoami", "/v1/keys")


class FakePlatform:
    def __init__(self) -> None:
        self.databases: dict[str, dict[str, list[dict]]] = {}
        self.schemas: dict[tuple[str, str], list[dict]] = {}
        self.requests: list[tuple[str, str]] = []
        self.busy_appends = 0          # next N appends answer 409
        self.rate_limited = 0          # next N POSTs answer 429, the account's rate limit
        self.console_conflicts = 0     # next N signed-in console requests answer 412, a concurrent change
        self.failed_appends = 0        # next N appends answer 500 (not retried)
        self.trials = 0                # free accounts handed out
        self.hybrid_refused = False    # hybrid search answers 400 (no embedder)
        # A search naming `rerank`: refused as a deployment without the triage
        # pass refuses it (501) unless `rerank_supported`; then graded by
        # `grade` (question, row) -> score, highest first, the best `k` kept.
        self.rerank_supported = False
        self.rerank_unknown = False    # a worker older than `rerank`: 400, an unknown field
        self.grade = None
        self.rerank_statuses: list[int] = []  # the next reranked searches answer these statuses, in order
        self.rerank_delay_s = 0.0      # a reranked search answers after this long
        self.upload_delay_s = 0.0      # an upload session's PUT answers after this long
        self.trickle_s = 0.0           # every answer is sent in TRICKLE_PIECES pieces, this long apart
        self.reranked: list[dict] = []  # each reranked search's body
        self.sql_searches: list[str] = []  # the database of each statement ranking through a search relation
        # An engine older than search relations in query_sql: every statement
        # ranking through one answers 400, while plain statements and the
        # search routes keep answering as they did.
        self.query_sql_unavailable = False
        self.hybrid_statuses: list[int] = []  # the next hybrid searches of `memory` answer these, in order
        self.hybrid_tables: list[str] = []  # the table of every hybrid search, in order
        self.hybrid_bodies: list[dict] = []  # the body of every hybrid search, in order
        self.failed_deletes = 0        # next N deletes answer 500
        self.refused_marker = None     # an append carrying a row with this text answers refused_status
        self.refused_status = 400
        self.over_budget = False       # every append answers 413 OVER_BUDGET (a busy worker)
        self.no_embedder = False       # create_table refuses embedding columns with 403
        self.no_embedding_server = False  # create_table refuses embedding columns with 400 (none deployed)
        self.schema_patch_refused = False  # a schema patch (adding a column) answers 403
        self.database_limit = None     # a key that may make no more: creates past this count answer 403
        self.refused_databases: set[str] = set()  # creating one of these answers 403 (a key for other databases)
        self.refused_tables: set[str] = set()  # creating a table of one of these names answers 403
        self.trial_status = None       # /v1/trial answers this status (501: no free accounts; 409: one per network)
        self.trial_without_key = False  # /v1/trial answers 200 with no api_key
        self.valid_keys = None         # a set: any other bearer key answers 401
        # The console: accounts by email ({"password", "user_id"}), the sessions
        # a password sign-in gave out, and the keys minted, by key id, each
        # {"api_key", "name", "capabilities", "db_pattern", "status"}.
        self.accounts: dict[str, dict] = {}
        self.sessions: dict[str, str] = {}
        self.minted: dict[str, dict] = {}
        self.keys_made = 0  # ever, so a key id is never given out twice, as on the platform
        self.password_enabled = True   # /v1/auth/config offers a password sign-in
        self.auth_config_status = None  # /v1/auth/config answers this status (404: an older platform)
        self.verify_email = True       # a sign-up mails a link (202), else it makes the account now (201)
        self.signups: list[str] = []   # each address a sign-up was asked for
        self.mint_status = None        # minting a key answers this status (402, 403)
        self.wrong_passwords = 0       # failed password sign-ins
        # Load jobs: uploads kept by their prefix, each load's (db, table, rows),
        # and each table's load record, as GET /v1/hydrate/{db}?table= answers it.
        self.uploads: dict[str, bytes] = {}
        self.loads: list[tuple[str, str, int]] = []
        self.load_records: dict[tuple[str, str], dict] = {}
        self.cards = None              # (status, body) of the table_card route; None: no such route
        self.card_questions: list[dict] = []  # what it was asked
        self.no_loads = False          # the uploads route answers 404 (a platform with no load jobs)
        self.upload_status = None      # opening an upload answers this status (400: one not taken from here)
        self.start_status = None       # starting a load answers this status
        self.failed_loads = 0          # next N loads end failed, with no row landed
        self.partial_failed_loads = 0  # next N loads land their first `partial_rows` rows, then end failed
        self.partial_rows = 1
        self.hold_loads = False        # loads started from now on run until finish_loads() or stop_loads()
        self.cancels: list[tuple[str, str]] = []  # each DELETE of a load, (db, table)
        self._held: dict[tuple[str, str], list[dict]] = {}  # a running load's rows, not committed yet
        self.stale_load_reads = 0      # next N record reads answer an earlier load's record
        self.keys_seen: list[str] = []  # the bearer key of every request
        self.user_agents: list[str] = []  # the User-Agent of every request
        self._bearer = ""              # the key of the POST being routed
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()

    def rows(self, db: str, table: str) -> list[dict]:
        return list(self.databases.get(db, {}).get(table, []))

    def finish_loads(self) -> None:
        """Every running load commits its rows and succeeds."""
        with self._lock:
            for (db, table), rows in list(self._held.items()):
                self.databases[db][table].extend({"_id": str(i), **r} for i, r in enumerate(rows))
                self.loads.append((db, table, len(rows)))
                self.load_records[(db, table)]["state"] = "succeeded"
            self._held.clear()

    def stop_loads(self) -> None:
        """Every running load stops before committing its rows, resumable."""
        with self._lock:
            for key in self._held:
                self.load_records[key]["state"] = "stopped"

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def _send(self, status: int, body=None, headers=None):
                # A worker's error is plain text; everything else here is JSON.
                text = isinstance(body, str)
                raw = body.encode() if text else json.dumps(body if body is not None else {}).encode()
                if status == 204:  # no content, as the platform answers a revoke
                    raw = b""
                self.send_response(status)
                self.send_header("Content-Type", "text/plain" if text else "application/json")
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                if not fake.trickle_s:
                    self.wfile.write(raw)
                    return
                step = max(1, -(-len(raw) // TRICKLE_PIECES))
                for at in range(0, len(raw), step):  # each piece within a socket timeout, the whole past it
                    self.wfile.write(raw[at:at + step])
                    self.wfile.flush()
                    time.sleep(fake.trickle_s)

            def _refused_key(self) -> bool:
                """Record the request's key; answer 401 when the platform does not know it."""
                key = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                fake.keys_seen.append(key)
                if fake.valid_keys is not None and key not in fake.valid_keys and self.path != "/v1/trial":
                    self._send(401, {"error": "invalid api key"})
                    return True
                return False

            def _console(self, method: str, body=None) -> bool:
                """Answer a console route (a session's, not a key's); False for any other."""
                path = urllib.parse.urlparse(self.path).path
                if not path.startswith(CONSOLE_ROUTES):
                    return False
                fake.requests.append((path, "{}"))
                fake.user_agents.append(self.headers.get("User-Agent") or "")
                session = fake.sessions.get(self.headers.get("X-Session-Token") or "")
                status, out, headers = fake._console(method, path.strip("/").split("/"), body or {}, session)
                self._send(status, out, headers)
                return True

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                with fake._lock:
                    if self._console("GET"):
                        return
                    fake.requests.append((parsed.path, "{}"))
                    fake.user_agents.append(self.headers.get("User-Agent") or "")
                    if self._refused_key():
                        return
                    params = dict(urllib.parse.parse_qsl(parsed.query))
                    parts = parsed.path.strip("/").split("/")
                    if parsed.path == "/v1/databases":
                        key = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                        self._send(200, [{"name": n} for n in fake.databases if fake.key_reaches(key, n)])
                    elif parts[:2] == ["v1", "hydrate"] and len(parts) == 3:
                        self._send(*fake._load_record(urllib.parse.unquote(parts[2]), params["table"]))
                    elif parts[:2] == ["v1", "table_card"] and len(parts) == 3 and fake.cards is not None:
                        fake.card_questions.append(params)
                        self._send(*fake.cards)
                    else:
                        self._send(404, {"error": "no route"})

            def do_DELETE(self):
                parsed = urllib.parse.urlparse(self.path)
                with fake._lock:
                    if self._console("DELETE"):
                        return
                    fake.requests.append((parsed.path, "{}"))
                    fake.user_agents.append(self.headers.get("User-Agent") or "")
                    if self._refused_key():
                        return
                    params = dict(urllib.parse.parse_qsl(parsed.query))
                    parts = parsed.path.strip("/").split("/")
                    if parts[:2] == ["v1", "hydrate"] and len(parts) == 3:
                        self._send(*fake._cancel(urllib.parse.unquote(parts[2]), params["table"]))
                    else:
                        self._send(404, {"error": "no route"})

            def do_PUT(self):
                # An upload session's PUT: its URL is its credential, no key.
                parsed = urllib.parse.urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(length)
                if fake.upload_delay_s:
                    time.sleep(fake.upload_delay_s)  # outside the lock: other requests go on meanwhile
                with fake._lock:
                    fake.requests.append((parsed.path, "{}"))
                    fake.user_agents.append(self.headers.get("User-Agent") or "")
                    prefix = parsed.path.removeprefix("/upload/").rsplit("/", 1)[0] + "/"
                    fake.uploads[prefix] = fake.uploads.get(prefix, b"") + data
                self._send(200, {})

            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                params = dict(urllib.parse.parse_qsl(parsed.query))
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else {}
                parts = parsed.path.strip("/").split("/")
                if isinstance(body, dict) and body.get("rerank") is not None and fake.rerank_delay_s:
                    time.sleep(fake.rerank_delay_s)  # outside the lock: other requests go on meanwhile
                with fake._lock:
                    if self._console("POST", body):
                        return
                    fake.requests.append((parsed.path, json.dumps(params)))
                    fake.user_agents.append(self.headers.get("User-Agent") or "")
                    if self._refused_key():
                        return
                    fake._bearer = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                    if fake.rate_limited > 0:
                        # The gateway's limit: checked after the key, before the request does anything.
                        fake.rate_limited -= 1
                        status, out, headers = 429, {"error": "rate limit exceeded"}, {"Retry-After": "1"}
                    else:
                        status, out, headers = fake._route(parts, params, body)
                self._send(status, out, headers)

        return Handler

    def key_reaches(self, api_key: str, database: str) -> bool:
        """Whether a key may address `database`: a key minted here only those
        its pattern matches (anchored, as the platform anchors it)."""
        for record in self.minted.values():
            if record["api_key"] == api_key:
                return re.fullmatch(f"(?:{record['db_pattern']})", database) is not None
        return True

    def add_account(self, email: str, password: str) -> None:
        self.accounts[email] = {"password": password, "user_id": f"user-{len(self.accounts) + 1}"}

    def _mint(self, name: str, capabilities: list, db_pattern: str) -> str:
        self.keys_made += 1
        key_id = f"{self.keys_made:016x}"
        api_key = f"inf_{key_id}_secret{self.keys_made}"
        self.minted[key_id] = {"api_key": api_key, "name": name, "capabilities": list(capabilities),
                               "db_pattern": db_pattern, "status": "active"}
        if self.valid_keys is not None:
            self.valid_keys.add(api_key)
        return api_key

    def _console(self, method: str, parts: list, body: dict, session):
        route = parts[1:]
        if route == ["auth", "config"]:
            if self.auth_config_status is not None:
                return self.auth_config_status, {"error": "no auth config for you"}, None
            return 200, {"providers": ["google", "github"], "mail": {"enabled": True},
                         "password": {"enabled": self.password_enabled, "verify_email": self.verify_email,
                                      "reset_by_mail": True}}, None
        if route == ["login", "password"]:
            if not self.password_enabled:
                return 404, {"error": "password sign-in is not offered here"}, None
            account = self.accounts.get(body.get("email", ""))
            if account is None or account["password"] != body.get("password"):
                self.wrong_passwords += 1
                return 401, {"error": "incorrect email or password"}, None
            token = f"session-{len(self.sessions) + 1}"
            self.sessions[token] = body["email"]
            return 200, {"redirect_to": "/"}, {"Set-Cookie": f"infino_session={token}; Path=/; HttpOnly"}
        if route == ["signup"]:
            self.signups.append(body["email"])
            if body["email"] in self.accounts and not self.verify_email:
                return 409, {"error": "the address already has a password"}, None
            if self.verify_email:
                return 202, {"email": body["email"]}, None
            self.add_account(body["email"], body["password"])
            return 201, {"redirect_to": "/"}, None
        if session is None:
            return 401, {"error": "no valid session"}, None
        if self.console_conflicts > 0:
            self.console_conflicts -= 1
            return 412, {"error": "changed meanwhile; try again"}, None
        if route == ["whoami"]:
            return 200, {"email": session, "user_id": self.accounts[session]["user_id"]}, None
        if route == ["keys"] and method == "GET":
            return 200, {"keys": [{"id": k, **{f: r[f] for f in ("name", "capabilities", "db_pattern", "status")}}
                                  for k, r in self.minted.items()]}, None
        if route == ["keys"] and method == "POST":
            if self.mint_status is not None:
                return self.mint_status, {"error": "no key for you"}, None
            return 200, {"api_key": self._mint(body.get("name", ""), body.get("capabilities") or [],
                                               body.get("db_pattern") or ".*")}, None
        if len(route) >= 2 and route[0] == "keys" and route[1] in self.minted:
            record = self.minted[route[1]]
            if method == "DELETE" and len(route) == 2:
                del self.minted[route[1]]
                if self.valid_keys is not None:
                    self.valid_keys.discard(record["api_key"])
                return 204, None, None
            if method == "POST" and route[2:] == ["rotate"]:
                if record["status"] == "expiring":
                    return 409, {"error": "key is already rotated out"}, None
                record["status"] = "expiring"
                return 200, {"api_key": self._mint(record["name"], record["capabilities"],
                                                   record["db_pattern"])}, None
        if len(route) >= 2 and route[0] == "keys":
            return 404, {"error": "no such key"}, None
        return 404, {"error": "no route"}, None

    def _route(self, parts, params, body):
        if parts == ["v1", "trial"]:
            if self.trial_status is not None:
                return self.trial_status, {"error": "no free account"}, None
            if self.trial_without_key:
                return 200, {"database": body["database"]}, None
            self.trials += 1
            self.databases.setdefault(body["database"], {})
            return 200, {"api_key": f"trial-key-{self.trials}", "database": body["database"],
                         "credit_cents": 500}, None
        if parts == ["v1", "databases"]:
            # A key that may make no more databases is refused before the name is looked at.
            if self.database_limit is not None and len(self.databases) >= self.database_limit:
                return 403, {"error": "this key may not create another database"}, None
            if body["name"] in self.refused_databases:
                return 403, {"error": f"this key may not create database {body['name']}"}, None
            if body["name"] in self.databases:
                return 409, {"error": "exists"}, None
            if not self.key_reaches(self._bearer, body["name"]):
                return 403, {"error": "the API key may not address this database"}, None
            self.databases[body["name"]] = {}
            return 200, {}, None
        op, db = parts[1], urllib.parse.unquote(parts[2])
        if op == "hydrate":
            return self._hydrate(db, parts[3:], body)
        if op == "delete" and params["table"] not in self.databases.get(db, {}):
            return 404, {"error": f"no table {params['table']} in database {db}"}, None
        tables = self.databases.setdefault(db, {})
        if op == "list_tables":
            return 200, list(tables), None
        if op == "schema":
            if body.get("patch") is not None:
                if self.schema_patch_refused:
                    return 403, {"error": "this key may not manage the database"}, None
                schema = self.schemas.setdefault((db, body["table_name"]), [])
                have = {f["name"] for f in schema}
                schema += [f for f in body["patch"].get("fields", []) if f["name"] not in have]
            return 200, self.schemas.get((db, body["table_name"]), []), None
        if op == "create_table":
            if body["table_name"] in tables:
                return 409, {"error": "exists"}, None
            if body["table_name"] in self.refused_tables:
                return 403, {"error": "this key may not create tables in the database"}, None
            if self.no_embedder and any(f["type"] == "embedding" for f in body["schema"]):
                return 403, {"error": "embedding columns are not enabled for this account"}, None
            if self.no_embedding_server and any(f["type"] == "embedding" for f in body["schema"]):
                return 400, {"error": NO_EMBEDDING_SERVER}, None
            # The platform refuses an embedding column declared non-nullable
            # (a row with no text has no vector); builds before it refused one
            # declared nullable.
            for f in body["schema"]:
                if f["type"] == "embedding" and "nullable" in f:
                    return 400, {"error": f'schema field "{f["name"]}" of type "embedding" cannot be '
                                          f'{"non-nullable" if f["nullable"] is False else "nullable"}'}, None
            types = {f["name"]: f["type"] for f in body["schema"]}
            for column in (body.get("indexes") or {}).get("fts", []):
                if types.get(column) != "large_utf8":  # the platform's rule for FTS columns
                    return 400, {"error": f'FTS column "{column}" must be LargeUtf8'}, None
            for index in (body.get("indexes") or {}).get("vector", []):
                if types.get(index["column"]) == "embedding":  # indexed by itself on the platform
                    return 400, {"error": f'indexes.vector names "{index["column"]}", an embedding column'}, None
                if types.get(index["column"]) != "vector":
                    return 400, {"error": f'indexes.vector column "{index["column"]}" must be declared '
                                          '{"type": "vector", "dim": n} in the schema'}, None
                [dim] = [f["dim"] for f in body["schema"] if f["name"] == index["column"]]
                if index.get("dim", dim) != dim:
                    return 400, {"error": f'indexes.vector dim {index["dim"]} is not the column\'s {dim}'}, None
            tables[body["table_name"]] = []
            self.schemas[(db, body["table_name"])] = body["schema"]
            return 200, {}, None
        if op == "append":
            if self.busy_appends > 0:
                self.busy_appends -= 1
                return 409, {"error": "busy"}, {"Retry-After": "0"}
            if self.failed_appends > 0:
                self.failed_appends -= 1
                return 500, {"error": "append error"}, None
            if self.over_budget:
                return 413, OVER_BUDGET, None
            if self.refused_marker and any(self.refused_marker in json.dumps(r) for r in body["data"]):
                return self.refused_status, {"error": "row refused"}, None
            if params["table"] not in tables:
                return 404, {"error": f"no table {params['table']}"}, None
            for f in self.schemas.get((db, params["table"]), []):
                if f["type"] != "vector":
                    continue
                for r in body["data"]:
                    v = r.get(f["name"])
                    if v is None and f.get("nullable", True):
                        continue
                    if not isinstance(v, list) or len(v) != f["dim"]:
                        return 400, {"error": f'column "{f["name"]}" takes a vector of {f["dim"]} floats'}, None
            rows = tables[params["table"]]
            for r in body["data"]:
                rows.append({"_id": str(len(rows)), **r})
            return 200, {}, None
        if op == "delete":
            if self.failed_deletes > 0:
                self.failed_deletes -= 1
                return 500, {"error": "delete error"}, None
            rows = tables[params["table"]]
            gone = {id(r) for r in self._where(db, params["table"], rows, params["predicate"])}
            kept = [r for r in rows if id(r) not in gone]
            matched = len(rows) - len(kept)
            tables[params["table"]] = kept
            return 200, {"matched": matched, "n_tombstoned": matched, "n_not_found": 0}, None
        if op in ("hybrid_search", "bm25_search") and body.get("rerank") is not None:
            return self._reranked(db, op, body)
        if op in ("hybrid_search", "bm25_search"):
            if op == "hybrid_search" and self.hybrid_refused:
                return 400, {"error": "no embedding server"}, None
            if op == "hybrid_search":
                self.hybrid_tables.append(body["table_name"])
                self.hybrid_bodies.append(body)
            if op == "hybrid_search" and self.hybrid_statuses and body["table_name"] == "memory":
                return self.hybrid_statuses.pop(0), {"error": "scripted"}, None
            schema = self.schemas.get((db, body["table_name"]), [])
            if op == "hybrid_search" and not any(f["name"] == body["vector_field"] for f in schema):
                return 400, {"error": f"no column {body['vector_field']}"}, None
            # The platform refuses a projection naming a column the table
            # lacks, as it does a statement's.
            have = {f["name"] for f in schema} | {"_id", "score"}
            for column in body.get("projection") or ():
                if column not in have:
                    return 400, {"error": f"query error: query: Schema error: No field named {column}."}, None
            if op == "hybrid_search":
                [field] = [f for f in schema if f["name"] == body["vector_field"]]
                if "vector_text" in body and field["type"] != "embedding":
                    return 400, {"error": f"vector_text: {body['vector_field']} is not an embedding column; "
                                          "send vector_query"}, None
                if "vector_query" in body and len(body["vector_query"]) != field.get("dim"):
                    return 400, {"error": f"vector_query is not {body['vector_field']}'s width"}, None
            text = body.get("text_query") or body.get("query") or ""
            field = body.get("text_field") or body.get("field_name")
            words = {w.lower() for w in re.findall(r"\w+", text)}
            hits = []
            for r in tables.get(body["table_name"], []):
                overlap = len(words & {w.lower() for w in re.findall(r"\w+", str(r.get(field, "")))})
                if overlap:
                    hits.append({**r, "score": float(overlap)})
            hits.sort(key=lambda h: -h["score"])
            return 200, {"data": hits[: body["k"]]}, None
        if op == "query_sql":
            searched = self._searched_sql(db, body)
            if searched is not None:
                return searched
            # The statements the plugin runs: a table's rows (the skills load,
            # whose ORDER BY and LIMIT are not applied), and rows or a count
            # where a predicate holds (the mirror's checks, a forget's lookup).
            m = re.match(r"SELECT (.*?) FROM (\w+)(?: WHERE (.*?))?(?: ORDER BY .*)?$", body["query"], re.S)
            if m.group(2) not in tables:
                return 400, {"error": f"table '{m.group(2)}' not found"}, None
            rows = list(tables[m.group(2)])
            if m.group(3) is not None:
                rows = self._where(db, m.group(2), rows, m.group(3))
            if m.group(1).startswith("count(*)"):
                return 200, {"data": [{"n": len(rows)}]}, None
            return 200, {"data": rows}, None
        return 404, {"error": f"no route {op}"}, None

    def _hydrate(self, db: str, rest: list[str], body: dict):
        """The load routes: open an upload session, or load an upload into a
        table by appending its NDJSON rows, as the append route takes them."""
        if self.no_loads:
            return 404, {"error": "no route hydrate"}, None
        if rest == ["uploads"]:
            if self.upload_status is not None:
                return self.upload_status, {"error": "this upload is not accepted"}, None
            prefix = f"uploads/{len(self.uploads) + len(self.loads)}-{len(self.requests)}/"
            self.uploads[prefix] = b""
            files = [{"name": f["name"], "url": f"{self.url}/upload/{prefix}{f['name']}"} for f in body["files"]]
            return 200, {"prefix": prefix, "files": files}, None
        table, prefix = body["table"], body["source"]["prefix"]
        if self.start_status is not None:
            return self.start_status, {"error": "this load is not accepted"}, None
        record = self.load_records.get((db, table))
        if record is not None and record["state"] in ("admitting", "pending", "running", "cancelling"):
            return 409, {"error": "a load of this table is running"}, {"Retry-After": "0"}
        request = {"table": table, "source": body["source"], "if_exists": body.get("if_exists")}
        if self.failed_loads > 0:
            self.failed_loads -= 1
            self.load_records[(db, table)] = {"state": "failed", "error": "scripted", "request": request}
            return 202, {"job": f"hydrate/{db}/{table}", "state": "admitting"}, None
        rows = [json.loads(line) for line in self.uploads[prefix].decode().splitlines() if line]
        if self.hold_loads:
            self._held[(db, table)] = rows
            self.load_records[(db, table)] = {"state": "running", "request": request}
            return 202, {"job": f"hydrate/{db}/{table}", "state": "admitting"}, None
        if self.partial_failed_loads > 0:
            self.partial_failed_loads -= 1
            self._route(["v1", "append", db], {"table": table}, {"data": rows[:self.partial_rows]})
            self.load_records[(db, table)] = {"state": "failed", "error": "scripted", "request": request}
            return 202, {"job": f"hydrate/{db}/{table}", "state": "admitting"}, None
        status, out, _ = self._route(["v1", "append", db], {"table": table}, {"data": rows})
        if status != 200:
            self.load_records[(db, table)] = {"state": "failed", "error": str(out), "request": request}
        else:
            self.loads.append((db, table, len(rows)))
            self.load_records[(db, table)] = {"state": "succeeded", "request": request}
        return 202, {"job": f"hydrate/{db}/{table}", "state": "admitting"}, None

    def _cancel(self, db: str, table: str):
        """DELETE a table's load: a running one stops before committing what it
        holds; a stopped one stays stopped and is offered no more; an ended
        one's record is cleared."""
        self.cancels.append((db, table))
        record = self.load_records.get((db, table))
        if record is None:
            return 404, {"error": "no load of this table"}
        if record["state"] in ("admitting", "pending", "running", "cancelling", "stopped"):
            self._held.pop((db, table), None)
            was = record["state"]
            record["state"] = "stopped"
            return 202, {"job": f"hydrate/{db}/{table}", "state": "stopped" if was == "stopped" else "cancelling"}
        del self.load_records[(db, table)]
        return 200, {}

    def _load_record(self, db: str, table: str):
        """A table's load record; an earlier load's while `stale_load_reads` lasts."""
        if self.stale_load_reads > 0:
            self.stale_load_reads -= 1
            return 200, {"state": "succeeded", "request": {"source": {"kind": "prefix", "prefix": "uploads/earlier/"}}}
        record = self.load_records.get((db, table))
        return (200, record) if record is not None else (404, {"error": "no load of this table"})

    def _searched_sql(self, db: str, body: dict):
        """A statement that ranks through a search relation, as the context
        engine sends it: the search the relation names, run as its route runs
        it (graded with the statement's `rerank`), then the statement's WHERE
        over its rows, best first; None for any other statement."""
        m = re.match(r"SELECT (.*?) FROM (hybrid_search|bm25_search)\('(\w+)', '(\w+)', '((?:[^']|'')*)'"
                     r"(?:, '(\w+)', (?:\{\{q:\"(.*?)\"\}\}|'([-0-9.e,]*)'))?, (\d+)\)(?: WHERE (.*?))? ORDER BY .*$",
                     body["query"], re.S)
        if m is None:
            return None
        if self.query_sql_unavailable:
            return 400, {"error": "query_sql: this engine has no search relation in a statement"}, None
        columns, op, table, field, terms, vec, text, floats, k, where = m.groups()
        self.sql_searches.append(db)
        # The platform refuses a statement naming a column the table lacks.
        schema = self.schemas.get((db, table))
        if schema is not None:
            have = {f["name"] for f in schema} | {"_id", "score"}
            for c in (c.strip().strip('"') for c in columns.split(",")):
                if c not in have:
                    return 400, {"error": f"query error: query: query_sql: Schema error: No field named {c}."}, None
        terms = terms.replace("''", "'")
        search = ({"table_name": table, "text_field": field, "text_query": terms, "mode": "or", "vector_field": vec,
                   **({"vector_text": text} if floats is None else
                      {"vector_query": [float(x) for x in floats.split(",") if x]})} if op == "hybrid_search"
                  else {"table_name": table, "field_name": field, "query": terms, "mode": "or"})
        search["k"] = 1_000_000
        search["projection"] = [c.strip().strip('"') for c in columns.split(",")]
        if body.get("rerank") is not None:
            search["rerank"] = {**body["rerank"], "k": 1_000_000}
        status, out, headers = self._route(["v1", op, db], {}, search)
        if status != 200:
            return status, out, headers
        rows = out.get("rows", out.get("data", []))
        rows = self._where(db, table, rows, where) if where else rows
        return 200, {"data": rows[: int(k)]}, None

    def _reranked(self, db: str, op: str, body: dict):
        """A search with `rerank`, as the platform answers it: refused where
        there is no triage pass; otherwise the search's rows (the plain
        search's, unscripted) graded for the question, best first, under
        `rows` beside the pass's coverage."""
        self.reranked.append(body)
        if self.rerank_unknown:
            # A worker older than the field: its request type refuses it, listing the fields it knows.
            fields = ("`table_name`, `text_field`, `text_query`, `mode`, `vector_field`, `vector_query`, `k`, "
                      "`projection`") if op == "hybrid_search" else "`table_name`, `field_name`, `query`, `k`"
            return 400, {"error": f"unknown field `rerank`, expected one of {fields}"}, None
        if not self.rerank_supported:
            return 501, {"error": "rerank is not available on this deployment: it runs no triage pass "
                                  "(ask.triage); send the query without `rerank`"}, None
        if self.rerank_statuses:
            return self.rerank_statuses.pop(0), {"error": "scripted"}, None
        plain = {k: v for k, v in body.items() if k != "rerank"}
        plain["k"] = max(int(body.get("k") or 0), RERANK_POOL)
        saved = (self.hybrid_refused, self.hybrid_statuses)
        self.hybrid_refused, self.hybrid_statuses = False, []
        try:
            status, out, headers = self._route(["v1", op, db], {}, plain)
        finally:
            self.hybrid_refused, self.hybrid_statuses = saved
        if status != 200:
            return status, out, headers
        question = body["rerank"]["question"]
        grade = self.grade or (lambda q, r: float(r.get("score") or 0.0))
        rows = sorted(out["data"], key=lambda r: -grade(question, r))
        k = body["rerank"].get("k") or body.get("k") or len(rows)
        return 200, {"rows": rows[:k], "rerank": {"graded": len(rows)}}, None

    def _where(self, db: str, table: str, rows: list[dict], predicate: str) -> list[dict]:
        """The rows a SQL predicate holds for, evaluated by SQLite over the
        table's columns (its schema's and its rows'), with the engine's
        `ends_with` function."""
        if not rows:
            return []
        columns = sorted({f["name"] for f in self.schemas.get((db, table), [])} | {k for r in rows for k in r})
        con = sqlite3.connect(":memory:")
        con.create_function("ends_with", 2,
                            lambda s, t: None if s is None or t is None else int(str(s).endswith(str(t))))
        con.create_function("strpos", 2,
                            lambda s, t: None if s is None or t is None else str(s).find(str(t)) + 1)
        quoted = ", ".join('"' + c + '"' for c in columns)
        con.execute(f"CREATE TABLE t (_i INTEGER, {quoted})")
        con.executemany(f"INSERT INTO t VALUES ({', '.join('?' * (len(columns) + 1))})",
                        [(i, *[r.get(c) if not isinstance(r.get(c), (dict, list)) else json.dumps(r.get(c))
                               for c in columns]) for i, r in enumerate(rows)])
        keep = {i for (i,) in con.execute(f"SELECT _i FROM t WHERE {predicate}")}
        con.close()
        return [r for i, r in enumerate(rows) if i in keep]

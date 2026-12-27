"""Load the tables into Infino Cloud and wait until they are ready to search.

    export INFINO_API_KEY=inf_...
    python 3_load.py --grants                       # who to give read access to your bucket
    python 3_load.py --bucket my-bucket             # load everything
    python 3_load.py --bucket my-bucket --only 'botsv1_*'

First copy data/tables and context into the bucket, under sec-ace/ (see the README). This makes two databases,
sec_ace_splunk and sec_ace_investigations. Every table goes in with the notes in context/, which Infino reads when it
describes the table to the agent. Running it again skips the tables that are already loaded.
"""
import argparse, fnmatch, glob, json, os, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
URL = os.environ.get("INFINO_URL", "https://api.platform.infino.ws").rstrip("/")
KEY = os.environ["INFINO_API_KEY"]
NOTES = {"sec_ace_splunk": "splunk.md", "sec_ace_investigations": "investigations.md"}


def api(method, path, body=None):
    """The reply, or None when there is nothing there yet (404). Waits when the service is busy."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
    for attempt in range(8):
        try:
            with urllib.request.urlopen(urllib.request.Request(URL + path, data, headers, method=method), timeout=60) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code not in (429, 502, 503, 504) or attempt == 7:
                raise SystemExit(f"{method} {path}: HTTP {e.code} {e.read().decode()[:400]}")
            time.sleep(3 * (attempt + 1))


def source(args, prefix):
    return {"kind": "bucket", "bucket": args.bucket, "prefix": prefix}


def state(database, table):
    job = api("GET", f"/v1/hydrate/{database}?table={table}")
    return (job or {}).get("state"), (job or {}).get("error")


def described(database, table):
    """Whether Infino has finished the table's description, which the agent reads first."""
    card = api("GET", f"/v1/table_card/{database}?table={table}&tier=enriched")
    return bool(((card or {}).get("enrichment") or {}).get("columns_described"))


def wait(what, tables, check):
    left = list(tables)
    while left:
        with ThreadPoolExecutor(4) as pool:
            left = [t for t, ok in zip(left, pool.map(lambda t: check(*t), left)) if not ok]
        print(f"{time.strftime('%H:%M:%S')} {what}: {len(tables) - len(left)} of {len(tables)}", flush=True)
        if left:
            time.sleep(20)


def loaded(database, table):
    s, error = state(database, table)
    if s in ("failed", "stopped"):
        raise SystemExit(f"{table} did not load: {error}")
    return s == "succeeded"


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--grants", action="store_true", help="print the identities to give read access, and stop")
    args.add_argument("--bucket", help="the bucket (on Azure, the container) that holds the files")
    args.add_argument("--prefix", default="sec-ace", help="the folder in the bucket")
    args.add_argument("--only", nargs="+", default=["*"], help="load only the tables that match these patterns")
    args = args.parse_args()
    if args.grants:
        print(json.dumps(api("GET", "/v1/storage/grants"), indent=2))
        raise SystemExit
    if not args.bucket:
        raise SystemExit("name the bucket with --bucket")
    existing = {d["name"] for d in api("GET", "/v1/databases")["databases"]}
    tables = []
    for database, notes in NOTES.items():
        names = [os.path.basename(p) for p in sorted(glob.glob(f"{HERE}/data/tables/{database}/*"))]
        names = [n for n in names if any(fnmatch.fnmatch(n, p) for p in args.only)]
        if names and database not in existing:
            api("POST", "/v1/databases", {"name": database})
        tables += [(database, n) for n in names]
        for n in names:
            if state(database, n)[0] is None:
                started = api("POST", f"/v1/hydrate/{database}", {
                    "table": n, "no_embed": True, "docs": [f"{args.prefix}/context/{notes}"],
                    "source": source(args, f"{args.prefix}/tables/{database}/{n}/")})
                if started is None:
                    raise SystemExit("This account can't load data yet. See 'What you need' in the README.")
    wait("loaded", tables, loaded)
    wait("described", tables, described)
    print("Ready.")

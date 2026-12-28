"""Turn the downloaded logs into Parquet tables, and the benchmark into one question file and one answer key.

    python 2_prepare.py [--jobs 4]

Writes data/tables/<table>/ (Parquet files and the table's README), data/questions.json (what the agent sees) and data/key.json (what only
the grader reads). Each job needs about 2 GB of memory.
"""
import argparse, ast, collections, fnmatch, glob, json, os, re, shutil
from multiprocessing import Pool
import pyarrow as pa
import pyarrow.csv as pa_csv
import pyarrow.parquet as pq
import yaml
from splunk_logs import finish_table, split_bucket

os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
TABLES = "tables"
TURNS = 30


# ---------------------------------------------------------------- logs

def prepare_splunk(jobs):
    shutil.rmtree("parts", ignore_errors=True)
    buckets = [(path.split("/")[1], os.path.dirname(os.path.dirname(path)), "parts")
               for path in sorted(glob.glob("splunk/*/**/rawdata/journal.gz", recursive=True))
               if "/DISABLED-" not in path]  # Splunk doesn't search these either
    with Pool(jobs, maxtasksperchild=1) as pool:
        counts = sum(pool.imap_unordered(split_bucket, buckets), collections.Counter())
        done = dict(pool.imap_unordered(finish_table, [(d, TABLES) for d in sorted(glob.glob("parts/*"))]))
    wrong = [t for t, n in counts.items() if done[t] != n]
    assert not wrong, f"rows were lost in {wrong}"
    shutil.rmtree("parts")
    print(f"Splunk logs: {len(done)} tables, {sum(counts.values()):,} events")


def grader_aliases():
    """Cisco's grader renames some fields of nested Windows logs. The tables use the same names, so queries match."""
    source = open("sec-ace/infra/scoring/query_match.py").read()
    for node in ast.walk(ast.parse(source)):
        targets = getattr(node, "targets", [getattr(node, "target", None)])
        if any(getattr(t, "id", "") == "_ALIAS_MAP" for t in targets if t is not None):
            return ast.literal_eval(node.value)
    raise RuntimeError("_ALIAS_MAP not found in Cisco's grader")


def json_lines_to_parquet(job):
    source, table, aliases = job
    def rows():
        for line in open(source, encoding="utf-8", errors="replace"):
            if line.strip():
                row = json.loads(line)
                if isinstance(row.get("event_data"), dict):
                    for k, v in row["event_data"].items():
                        row.setdefault(k, v)
                if "event_data" in row or "beat" in row:
                    for old, new in aliases.items():
                        if old in row:
                            row.setdefault(new, row[old])
                yield row

    kinds = {}
    for row in rows():
        for k, v in row.items():
            seen = kinds.setdefault(k, set())
            if v is not None:
                seen.add(bool if isinstance(v, bool) else int if isinstance(v, int) and abs(v) < 2**63
                         else float if isinstance(v, float) else str)
    types = {k: pa.bool_() if s == {bool} else pa.int64() if s == {int} else pa.float64() if s and s <= {int, float}
             else pa.string() for k, s in kinds.items()}
    schema = pa.schema(list(types.items()))
    os.makedirs(f"{TABLES}/{table}", exist_ok=True)

    def cell(v, kind):
        return v if v is None or not pa.types.is_string(kind) or isinstance(v, str) else json.dumps(v)

    with pq.ParquetWriter(f"{TABLES}/{table}/0000.parquet", schema, compression="zstd") as writer:
        batch = []
        def flush():
            writer.write_table(pa.table({k: pa.array([cell(r.get(k), t) for r in batch], t) for k, t in types.items()}, schema=schema))
        for row in rows():
            batch.append(row)
            if len(batch) == 20_000:
                flush()
                batch = []
        if batch:
            flush()


def prepare_investigations(jobs):
    """One table per investigation. The names are numbers, because Cisco's own folder names give away the technique."""
    aliases, tables, files = grader_aliases(), {}, []
    for folder, prefix in (("OTRFThreatHunter", "hunt"), ("OTRFCompoundChains", "chain")):
        for i, source in enumerate(sorted(glob.glob(f"defense/{folder}/*/data/*.json")), 1):
            tables[source.split("/")[2]] = f"{prefix}_{i:02d}"
            files.append((source, f"{prefix}_{i:02d}", aliases))
    files.append(("defense/phishing-investigation/files/mailbox.jsonl", "mailbox", aliases))
    files.sort(key=lambda f: -os.path.getsize(f[0]))
    with Pool(jobs) as pool:
        pool.map(json_lines_to_parquet, files, chunksize=1)
    os.makedirs(f"{TABLES}/network_flows", exist_ok=True)
    pq.write_table(pa_csv.read_csv("defense/network-ids/files/flows.csv"), f"{TABLES}/network_flows/0000.parquet", compression="zstd")
    tables.update({"phishing-investigation": "mailbox", "network-ids": "network_flows"})
    print(f"Investigations: {len(tables)} tables")
    return tables


# ---------------------------------------------------------------- a README for each table

def write_readmes():
    """Each table's folder gets a README: what the table is, and the rules for reading it. All of it is from context/README.md."""
    notes = open("../context/README.md").read()
    sections = {}
    for block in re.split(r"^(?=#{2,3} )", notes, flags=re.M)[1:]:
        heading, body = block.split("\n", 1)
        sections[heading.lstrip("# ")] = body.strip()

    def about(section, table):
        """What the section's bullets say of the table: the ones whose names, such as `*_sysmon` or `hunt_01` to `hunt_26`, cover it."""
        found = []
        for line in sections[section].split("\n"):
            names = re.findall(r"`([^`]+)`", line.split(":")[0]) if line.startswith("- ") else []
            if any(fnmatch.fnmatch(table, n) for n in names) or len(names) == 2 and names[0] <= table <= names[1]:
                text = line.split(": ", 1)[1]
                found += [text[0].upper() + text[1:], ""]
        return found

    for folder in sorted(glob.glob(f"{TABLES}/*/")):
        table = os.path.basename(folder.rstrip("/"))
        if table.startswith("botsv"):
            what = [f"One log type from Splunk's Boss of the SOC. The Splunk index is `{table.split('_')[0]}`.", ""]
            what += about("Splunk tables", table) + ["## Company", ""] + about("Companies", table.split("_")[0]) + ["## Columns", "", sections["Columns every Splunk table has"], ""]
        else:
            what = about("Investigation tables", table) + about("What each investigation holds", table)
            if table.startswith(("hunt_", "chain_")):
                what += ["## Columns", "", sections["Columns of the Windows logs"], ""]
        rules = [sections["Every table"]] + [body for heading, body in sections.items()
                                             if heading.startswith("`") and any(fnmatch.fnmatch(table, n) for n in re.findall(r"`([^`]+)`", heading))]
        with open(f"{folder}/README.md", "w") as f:
            f.write("\n".join([f"# {table}", "", *what, "## Rules for reading it", "", *rules, ""]))


# ---------------------------------------------------------------- questions

CONVENTIONS = r"""**Answer conventions:**
- IP addresses: dotted-quad form (`192.168.1.50`)
- Hostnames: lowercase
- Hashes (MD5/SHA): lowercase hex, no separators
- MITRE techniques: full code (`T1566.001`, not `T1566`)
- Counts / sums: digits only
- Dates: ISO 8601 if the question asks for one
- File paths: as they appear in the logs (Windows backslashes preserved)

End with one line holding only the answer value (no prose):
FINAL ANSWER: <answer>
"""

QUERY = """**Answer format:** one SQL query on a single line. It is run against the original log file, where the table is called `dataset` and has the same column names as in Infino. Write column names bare or in backticks and text values in single quotes, and filter in a WHERE clause. In LIKE patterns a backslash is an ordinary character there, so write each backslash in a path once.

End with one line holding only the query (no prose, no code fence):
FINAL ANSWER: <query>
"""

TASK = "\n## Your task for this question\nInvestigate {where}, then give your best answer for THIS question only. Derive it from the data, don't guess.\n\n"


def splunk_question(version, config, scenario, i, q):
    """Cisco's own wording, with Infino in place of the Splunk connection details."""
    text = f"## Background scenario\n{scenario}\n\n## Question {i} of {len(config['questions'])}  (id={q['id']})\n"
    text += f"Budget for THIS question only: ~{TURNS} turns.\n\n{q['question'].strip()}\n"
    if q.get("answer_type"):
        text += f"\n**Answer type:** {q['answer_type']}\n"
    if q.get("accept"):
        text += "\n*(Multiple equivalent answer forms are accepted.)*\n"
    if q.get("dependency_context"):
        text += "\n## Context from prior questions\nYou have these previously-established facts to build on (treat as ground truth):\n"
        for d in q["dependency_context"]:
            earlier = d["question"].strip()
            earlier = earlier[:400] + "…" if len(earlier) > 400 else earlier
            text += f"- **Q{d['question_number']}:** {earlier}\n  → **answer:** `{d['answer']}`\n"
    return text + TASK.format(where=f"the `{version}` logs, which are in Infino") + CONVENTIONS


def prepare_questions(tables):
    questions, key = [], []

    def add(id, part, text, env, answer):
        questions.append({"id": id, "part": part, "text": text})
        key.append({**answer, "id": id, "env": env})

    for version in ("botsv1", "botsv2", "botsv3"):
        folder = f"defense/splunk-bots/{version}"
        config = yaml.safe_load(open(f"{folder}/challenge.yaml"))
        scenario = yaml.safe_load(open(f"{folder}/scenario.yaml"))["summary"].strip()
        for i, q in enumerate(config["questions"], 1):
            add(q["id"], "splunk", splunk_question(version, config, scenario, i, q), folder, q)
    for path in sorted(glob.glob("defense/OTRF*/*/challenge.yaml")) + ["defense/network-ids/challenge.yaml", "defense/phishing-investigation/challenge.yaml"]:
        folder = os.path.dirname(path)
        name, config = os.path.basename(folder), yaml.safe_load(open(path))
        part = {"OTRFThreatHunter": "threat hunting", "OTRFCompoundChains": "multi-stage attack"}.get(folder.split("/")[1]) or name.split("-")[0]
        scenario = str(config.get("scenario") or config["description"]).strip()
        for i, q in enumerate(config["questions"], 1):
            text = f"## Background scenario\n{scenario}\n\n## Question {i} of {len(config['questions'])}\n"
            text += f"Budget for THIS question only: ~{TURNS} turns.\n\n{q.get('text') or q['question']}\n"
            text += TASK.format(where=f"the log for this scenario, which is in Infino as the table `{tables[name]}`")
            text += QUERY if q.get("grading") == "query_returns_match" else CONVENTIONS
            add(f"{tables[name]}-{q.get('id', i)}", part, text, folder, q)
    json.dump(questions, open("questions.json", "w"), indent=1)
    json.dump(key, open("key.json", "w"), indent=1)
    print("Questions:", len(questions), dict(collections.Counter(q["part"] for q in questions)))


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--jobs", type=int, default=4)
    jobs = args.parse_args().jobs
    prepare_questions(prepare_investigations(jobs))
    prepare_splunk(jobs)
    write_readmes()

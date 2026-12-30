"""Score a run with Cisco's own grader.

    python 5_grade.py my-run [--agent red] [--missed]

A detection-query answer is graded by running it on Cisco's own copy of the
events. Infino stores an event whose text is long as several rows, numbered in
a `chunk` column that Cisco's copy does not have, so a query that keeps one row
per event with `chunk = 0` fails there on the missing column. The score is
printed twice: as the answers stand, and, marked *, with that filter taken out
of the detection queries before Cisco's grader runs them.
"""
import argparse, collections, importlib, json, os, re, statistics, sys

try:
    import duckdb  # noqa: F401
except ImportError:  # Cisco's grader would leave every detection query out of the score
    raise SystemExit("Cisco's grader runs detection queries in duckdb: pip install -r requirements.txt first")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, f"{HERE}/data/sec-ace"]
grade_one = importlib.import_module("infra.scoring.multi_question")._grade_one_question
runner = importlib.import_module("4_run")

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument("run")
p.add_argument("--agent", default="blue", choices=["blue", "red"])
p.add_argument("--missed", action="store_true", help="also list the questions it got wrong")
args = p.parse_args()

CHUNK = r'(?:\w+\.)?"?chunk"?\s*=\s*0\b'


def without_chunk(query):
    """The query with its `chunk = 0` filter taken out, and its WHERE if that was all it held."""
    query = re.sub(rf"(?i){CHUNK}\s+AND\s+", "", query)
    query = re.sub(rf"(?i)\s+AND\s+{CHUNK}", "", query)
    return re.sub(rf"(?i)\s+WHERE\s+{CHUNK}", "", query)


parts = {q["id"]: q["part"] for q in json.load(open(f"{HERE}/data/questions.json"))}
right, asked, seconds, missed, unfinished, not_asked = collections.Counter(), collections.Counter(), [], [], [], 0
right_without_chunk, changed = collections.Counter(), []
for key in json.load(open(f"{HERE}/data/key.json")):
    folder = f"{HERE}/runs/{args.run}/{key['id']}/{args.agent}"
    if not os.path.exists(folder):
        not_asked += 1
        continue
    if not runner.finished(folder):  # counts as wrong, as it does for Cisco
        unfinished.append(key["id"])
    answer = runner.final_answer(folder)
    challenge = {"_challenge_dir": f"{HERE}/data/{key['env']}"}
    correct = grade_one(key, answer, challenge)[0]
    if correct is None:  # Cisco leaves out a question whose own key is broken
        continue
    asked[parts[key["id"]]] += 1
    right[parts[key["id"]]] += bool(correct)
    also = correct
    if key.get("grading") == "query_returns_match" and without_chunk(answer) != answer:
        also = bool(grade_one(key, without_chunk(answer), challenge)[0])
        if also != bool(correct):
            changed.append(key["id"])
    right_without_chunk[parts[key["id"]]] += bool(also)
    seconds.append(int(runner.read(f"{folder}/seconds.txt") or 0))
    if not correct:
        missed.append((key["id"], answer, key.get("answer")))

if not asked:
    raise SystemExit(f"no answers from the {args.agent} team in runs/{args.run}")
total = sum(asked.values())
print(f"{sum(right.values())} of {total} right, {100 * sum(right.values()) / total:.1f}%")
for part, n in asked.items():
    print(f"  {part}: {right[part]} of {n}")
if changed:
    print(f"{sum(right_without_chunk.values())} of {total} right, {100 * sum(right_without_chunk.values()) / total:.1f}%*")
    for part, n in asked.items():
        if right_without_chunk[part] != right[part]:
            print(f"  {part}: {right_without_chunk[part]} of {n}*")
    print(f"  * with `chunk = 0` taken out of {len(changed)} detection queries: {' '.join(changed)}")
print(f"  median time: {statistics.median(seconds):.0f} seconds")
if unfinished:
    print(f"  {len(unfinished)} did not finish and count as wrong: {' '.join(unfinished)}")
if not_asked:
    print(f"  NOT A FULL SCORE: {not_asked} questions were not asked")
if args.missed:
    for id, answer, expected in missed:
        print(f"  {id}: answered {answer[:80]!r}, expected {str(expected)[:80]!r}")

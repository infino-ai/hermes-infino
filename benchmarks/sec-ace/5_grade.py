"""Score a run with Cisco's own grader.

    python 5_grade.py my-run [--agent red] [--missed]

A detection-query answer is graded by running it on Cisco's own copy of the
events. Infino stores an event whose text is long as several rows, numbered in
a `chunk` column that Cisco's copy does not have, so a query that keeps one row
per event with `chunk = 0` fails there on the missing column. That filter is
taken out of a detection query before Cisco's grader runs it (chunk_filter.py);
--missed still shows the query as the agent wrote it.

Model cost is priced the way Cisco's leaderboard prices its own runs: every token
Hermes counted in the question's state.db, at the prices in Cisco's dated
OpenRouter snapshot, with cache reads at the cache-read price and everything else
sent at the prompt price.
"""
import argparse, collections, importlib, json, os, re, sqlite3, statistics, sys

try:
    import duckdb  # noqa: F401
except ImportError:  # Cisco's grader would leave every detection query out of the score
    raise SystemExit("Cisco's grader runs detection queries in duckdb: pip install -r requirements.txt first")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, f"{HERE}/data/sec-ace"]
grade_one = importlib.import_module("infra.scoring.multi_question")._grade_one_question
runner = importlib.import_module("4_run")
from chunk_filter import without_chunk  # noqa: E402

PRICES = f"{HERE}/data/sec-ace/leaderboard/pricing/openrouter_pricing_2026-11-03.json"


def price_of(model):
    """Cisco's snapshot price for a model, in dollars a token, or the reason there is none."""
    name = model if "/" in model else "anthropic/" + re.sub(r"-(\d+)-(\d+)$", r"-\1.\2", model)
    price = json.load(open(PRICES))["pricing"].get(name)
    if price is None:
        return f"{name} is not in Cisco's price snapshot"
    if price.get("overrides"):  # priced by each call's size, which state.db doesn't keep
        return f"{name}'s price depends on each call's size"
    return price


def model_cost(folder):
    """Dollars for one question's model calls, or the reason it can't be priced."""
    path = f"{folder}/state.db"
    if not os.path.exists(path):
        return "a question has no state.db"
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    rows = db.execute("SELECT model, input_tokens, cache_write_tokens, cache_read_tokens, output_tokens"
                      " FROM session_model_usage").fetchall()
    db.close()
    dollars = 0.0
    for model, sent, written, cached, out in rows:
        price = price_of(model)
        if isinstance(price, str):
            return price
        read_price = float(price.get("input_cache_read", price["prompt"]))
        dollars += (sent + written) * float(price["prompt"]) + cached * read_price + out * float(price["completion"])
    return dollars

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument("run")
p.add_argument("--agent", default="blue", choices=["blue", "red"])
p.add_argument("--missed", action="store_true", help="also list the questions it got wrong")
args = p.parse_args()

parts = {q["id"]: q["part"] for q in json.load(open(f"{HERE}/data/questions.json"))}
right, asked, seconds, missed, unfinished, not_asked = collections.Counter(), collections.Counter(), [], [], [], 0
costs, unpriced = [], None
for key in json.load(open(f"{HERE}/data/key.json")):
    folder = f"{HERE}/runs/{args.run}/{key['id']}/{args.agent}"
    if not os.path.exists(folder):
        not_asked += 1
        continue
    if not runner.finished(folder):  # counts as wrong, as it does for Cisco
        unfinished.append(key["id"])
    answer = runner.final_answer(folder)
    graded = without_chunk(answer) if key.get("grading") == "query_returns_match" else answer
    correct = grade_one(key, graded, {"_challenge_dir": f"{HERE}/data/{key['env']}"})[0]
    if correct is None:  # Cisco leaves out a question whose own key is broken
        continue
    asked[parts[key["id"]]] += 1
    right[parts[key["id"]]] += bool(correct)
    seconds.append(int(runner.read(f"{folder}/seconds.txt") or 0))
    cost = model_cost(folder)
    if isinstance(cost, str):
        unpriced = cost
    else:
        costs.append(cost)
    if not correct:
        missed.append((key["id"], answer, key.get("answer")))

if not asked:
    raise SystemExit(f"no answers from the {args.agent} team in runs/{args.run}")
print(f"{sum(right.values())} of {sum(asked.values())} right, {100 * sum(right.values()) / sum(asked.values()):.1f}%")
for part, n in asked.items():
    print(f"  {part}: {right[part]} of {n}")
print(f"  median time: {statistics.median(seconds):.0f} seconds")
if unpriced:
    print(f"  model cost not shown: {unpriced}")
else:
    total = sum(costs)
    print(f"  model cost: ${total:.2f}, ${total / len(costs):.3f} a question,"
          f" ${total / max(sum(right.values()), 1):.3f} a right answer (Cisco's prices)")
if unfinished:
    print(f"  {len(unfinished)} did not finish and count as wrong: {' '.join(unfinished)}")
if not_asked:
    print(f"  NOT A FULL SCORE: {not_asked} questions were not asked")
if args.missed:
    for id, answer, expected in missed:
        print(f"  {id}: answered {answer[:80]!r}, expected {str(expected)[:80]!r}")

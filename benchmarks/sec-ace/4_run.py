"""Ask the questions: one Hermes agent per question, each in its own container.

    export INFINO_API_KEY=inf_... ANTHROPIC_API_KEY=sk-ant-...   # OPENROUTER_API_KEY=sk-or-... for a model that isn't Claude
    python 4_run.py my-run                          # all 325 questions
    python 4_run.py my-run --only 'botsv1-q10*'     # some of them
    export INFINO_RED_API_KEY=inf_...               # the red team's own key
    python 4_run.py my-run --red-team               # then have a second agent challenge each answer

Answers go to runs/<name>/<question>/<agent>/. A run that was stopped carries on where it left off.
"""
import argparse, fnmatch, json, os, re, socket, subprocess, threading, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = "sec-ace-hermes"
DATABASE = "sec_ace"
TIMED_OUT = "124"  # the exit code of `timeout`
INFINO_URL = os.environ.setdefault("INFINO_URL", "https://api.platform.infino.ws").rstrip("/")

RED_TEAM = """
You are the red team on a team of two Hermes agents that share the team's Infino database, where every message and tool call of each agent is kept as it happens. The blue team investigates as the defender and answers; you think as the attacker in this incident and challenge its answer.
The blue team's session on this question: {session}. It answered: {answer}
Start by reading how it got there, all of it, in the team's Infino database (SELECT seq, chunk, role, content, tool_name, tool_args, tool_result FROM conversations WHERE session_id = '{session}' ORDER BY seq, chunk).
Then work from your side. At the step this question asks about, what would you have done, how would you have hidden it, and what traces would it leave? Hunt for those traces in the logs, especially where the blue team didn't look.
Then answer the question from what both sides found, in exactly the form it asks for. End with the same FINAL ANSWER line.
"""


def read(path):
    return open(path).read() if os.path.exists(path) else ""


def final_answer(folder):
    found = re.findall(r"FINAL ANSWER:\**\s*(.*)", read(f"{folder}/answer.txt"))
    return found[-1].strip().strip("*`").strip() if found else ""


def finished(folder):
    """The agent answered, or used up its time. Either way the question is not asked again."""
    return read(f"{folder}/exit_code.txt").strip() in ("0", TIMED_OUT)


def claude(model):
    """Claude models go straight to Anthropic; any other model goes through OpenRouter."""
    return model.startswith("claude-")


def model_key(model):
    return "ANTHROPIC_API_KEY" if claude(model) else "OPENROUTER_API_KEY"


def network(model):
    """The agent can reach its model and Infino by name, and nothing else: it has no DNS, so it can't look answers up."""
    hosts = {"api.anthropic.com" if claude(model) else "openrouter.ai", urllib.parse.urlparse(INFINO_URL).hostname}
    return ["--dns", "127.0.0.1", *(a for h in sorted(hosts) for a in ("--add-host", f"{h}:{socket.gethostbyname(h)}"))]


starting = threading.Lock()


def ask(run, question, agent, model, text, key):
    folder = f"{HERE}/runs/{run}/{question['id']}/{agent}"
    if finished(folder):
        return True
    os.makedirs(folder, exist_ok=True)
    os.chmod(folder, 0o777)  # the container's user writes here
    open(f"{folder}/question.txt", "w").write(text)
    with starting:  # a few seconds apart
        time.sleep(3)
    subprocess.run([ENGINE, "run", "--rm", "--init", "--memory", "4g", *network(model), "-v", f"{folder}:/out",
                    "-e", f"MODEL={model}",
                    "-e", f"AUTHOR={agent}", "-e", f"DATABASE={DATABASE}", "-e", "INFINO_URL", "-e", "INFINO_API_KEY",
                    "-e", model_key(model), IMAGE, "bash", "/home/agent/answer.sh"],
                   stdout=open(f"{folder}/container.log", "w"), stderr=subprocess.STDOUT,
                   env={**os.environ, "INFINO_API_KEY": key})  # each agent signs in with its own key
    result = final_answer(folder) or "(no answer)" if finished(folder) else "FAILED, see " + folder
    print(f"{time.strftime('%H:%M:%S')} {question['id']} {agent} {read(folder + '/seconds.txt').strip()}s: {result[:200]}", flush=True)
    return finished(folder)


def investigate(args, question):
    """Ask the blue team, then the red team if there is one. Returns whether every agent finished."""
    if not ask(args.run, question, "blue", args.model, question["text"], os.environ["INFINO_API_KEY"]):
        return False
    if not args.red_team:
        return True
    blue = f"{HERE}/runs/{args.run}/{question['id']}/blue"
    session = re.findall(r"session_id:\s*(\S+)", read(f"{blue}/stderr.txt"))
    if not session:
        print(f"{question['id']} red FAILED: the blue team left no session to read, see {blue}", flush=True)
        return False
    text = question["text"] + RED_TEAM.format(answer=final_answer(blue) or "(no answer)", session=session[-1])
    return ask(args.run, question, "red", args.red_model or args.model, text, os.environ["INFINO_RED_API_KEY"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", help="a name for this run")
    p.add_argument("--only", nargs="+", default=["*"], help="ask only the questions whose id matches these patterns")
    p.add_argument("--parallel", type=int, default=4, help="agents at a time, each with up to 4 GB of memory")
    p.add_argument("--model", default="claude-opus-5-5", help="a Claude model, or any OpenRouter model")
    p.add_argument("--red-team", action="store_true", help="have a second agent challenge each answer")
    p.add_argument("--red-model", help="the red team's model, if not the same")
    args = p.parse_args()
    ENGINE = os.environ.get("CONTAINER_ENGINE", "docker")
    models = [args.model] + ([args.red_model or args.model] if args.red_team else [])
    for name in ["INFINO_API_KEY"] + [model_key(m) for m in models] + (["INFINO_RED_API_KEY"] if args.red_team else []):
        if not os.environ.get(name):
            raise SystemExit(f"set {name} first")
    questions = [q for q in json.load(open(f"{HERE}/data/questions.json")) if any(fnmatch.fnmatch(q["id"], o) for o in args.only)]
    if not questions:
        raise SystemExit(f"no question's id matches {' '.join(args.only)}")
    print(f"{len(questions)} questions, {args.parallel} at a time")
    with ThreadPoolExecutor(args.parallel) as pool:
        failed = [q["id"] for q, ok in zip(questions, pool.map(lambda q: investigate(args, q), questions)) if not ok]
    if failed:
        raise SystemExit(f"{len(failed)} questions FAILED: {' '.join(failed)}\nRun the same command again to ask only these.")

"""Ask the questions: one Hermes agent per question, each in its own container.

    export INFINO_API_KEY=inf_... OPENROUTER_API_KEY=sk-or-...
    python 4_run.py my-run                          # all 325 questions
    python 4_run.py my-run --only 'botsv1-q10*'     # some of them
    python 4_run.py my-run --red-team               # then have a second agent challenge each answer

Answers go to runs/<name>/<question>/<agent>/. A run that was stopped carries on where it left off.
"""
import argparse, fnmatch, json, os, re, socket, subprocess, threading, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = "sec-ace-hermes"
INFINO_URL = os.environ.setdefault("INFINO_URL", "https://api.platform.infino.ws").rstrip("/")

RED_TEAM = """
You are the red team: think as the attacker in this incident. The blue team investigated it and answered: {answer}
Start by reading how it got there. Its session is in the team's Infino database: SELECT role, content, tool_args, tool_result FROM conversations WHERE session_id = '{session}' ORDER BY seq
Then work from your side. At the step this question asks about, what would you have done, how would you have hidden it, and what traces would it leave? Hunt for those traces in the logs, especially where the blue team didn't look.
Then answer the question from what both sides found, in exactly the form it asks for. End with the same FINAL ANSWER line.
"""


def read(path):
    return open(path).read() if os.path.exists(path) else ""


def final_answer(folder):
    found = re.findall(r"FINAL ANSWER:\**\s*(.*)", read(f"{folder}/answer.txt"))
    return found[-1].strip().strip("*`").strip() if found else ""


def answered(folder):
    return read(f"{folder}/exit_code.txt").strip() == "0"


def network():
    """The agent can reach the model and Infino by name, and nothing else: it has no DNS, so it can't look answers up."""
    hosts = {"openrouter.ai", urllib.parse.urlparse(INFINO_URL).hostname}
    return ["--dns", "127.0.0.1", *(a for h in sorted(hosts) for a in ("--add-host", f"{h}:{socket.gethostbyname(h)}"))]


starting = threading.Lock()


# The notes on how to read each database's logs. Hermes reads them as its AGENTS.md, a team's standing instructions.
NOTES = {"sec_ace_splunk": "splunk.md", "sec_ace_investigations": "investigations.md"}


def ask(run, question, agent, model, text):
    folder = f"{HERE}/runs/{run}/{question['id']}/{agent}"
    if answered(folder):
        return
    os.makedirs(folder, exist_ok=True)
    os.chmod(folder, 0o777)  # the container's user writes here
    open(f"{folder}/question.txt", "w").write(text)
    with starting:  # a few seconds apart
        time.sleep(3)
    subprocess.run([ENGINE, "run", "--rm", "--init", "--memory", "4g", *network(), "-v", f"{folder}:/out",
                    "-v", f"{HERE}/context/{NOTES[question['database']]}:/home/agent/work/AGENTS.md:ro", "-e", f"MODEL={model}",
                    "-e", f"AUTHOR={agent}", "-e", f"DATABASE={question['database']}", "-e", "INFINO_URL", "-e", "INFINO_API_KEY",
                    "-e", "OPENROUTER_API_KEY", IMAGE, "bash", "/home/agent/answer.sh"],
                   stdout=open(f"{folder}/container.log", "w"), stderr=subprocess.STDOUT)
    result = final_answer(folder) or "(no answer)" if answered(folder) else "did not finish, see " + folder
    print(f"{time.strftime('%H:%M:%S')} {question['id']} {agent} {read(folder + '/seconds.txt').strip()}s: {result[:100]}", flush=True)


def investigate(args, question):
    ask(args.run, question, "blue", args.model, question["text"])
    if args.red_team:
        blue = f"{HERE}/runs/{args.run}/{question['id']}/blue"
        session = re.findall(r"session_id:\s*(\S+)", read(f"{blue}/stderr.txt"))
        if answered(blue) and session:
            text = question["text"] + RED_TEAM.format(answer=final_answer(blue) or "(no answer)", session=session[-1])
            ask(args.run, question, "red", args.red_model or args.model, text)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", help="a name for this run")
    p.add_argument("--only", nargs="+", default=["*"], help="ask only the questions whose id matches these patterns")
    p.add_argument("--parallel", type=int, default=4, help="agents at a time, each with up to 4 GB of memory")
    p.add_argument("--model", default="anthropic/claude-opus-5.5", help="any OpenRouter model")
    p.add_argument("--red-team", action="store_true", help="have a second agent challenge each answer")
    p.add_argument("--red-model", help="the red team's model, if not the same")
    args = p.parse_args()
    ENGINE = os.environ.get("CONTAINER_ENGINE", "docker")
    for name in ("INFINO_API_KEY", "OPENROUTER_API_KEY"):
        if not os.environ.get(name):
            raise SystemExit(f"set {name} first")
    questions = [q for q in json.load(open(f"{HERE}/data/questions.json")) if any(fnmatch.fnmatch(q["id"], o) for o in args.only)]
    print(f"{len(questions)} questions, {args.parallel} at a time")
    with ThreadPoolExecutor(args.parallel) as pool:
        list(pool.map(lambda q: investigate(args, q), questions))

"""Behavioural checks for the Acme benchmark scripts."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

ACME = Path(__file__).resolve().parent.parent / "benchmarks" / "acme"
RUN_SH = ACME / "4_run.sh"


def acme_copy(tmp_path: Path) -> Path:
    acme = tmp_path / "acme"
    acme.mkdir()
    shutil.copy(RUN_SH, acme / "4_run.sh")
    return acme


def fake_installers(tmp_path: Path) -> Path:
    """A `curl` that writes installers which record themselves and fail on request."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text("""#!/usr/bin/env bash
out=
url=
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out=$2; shift 2 ;;
    -*) shift ;;
    *) url=$1; shift ;;
  esac
done
case "$url" in
  *hermes-agent*) name=hermes; rc=$HERMES_INSTALL_RC ;;
  *hermes-infino*) name=infino; rc=$INFINO_INSTALL_RC ;;
  *) exit 2 ;;
esac
cat > "$out" <<INSTALLER
#!/usr/bin/env bash
echo $name >> "\\$INSTALL_LOG"
mkdir -p "\\$HOME/.hermes"
echo $name > "\\$HOME/$name-installed"
echo "\\$HOME" > "\\$HOME/home-at-install"
exit $rc
INSTALLER
""")
    curl.chmod(0o755)
    hermes = bin_dir / "hermes"
    hermes.write_text("""#!/usr/bin/env bash
# Stop the run right after install, before the benchmark itself.
if [ "$1" = "--version" ]; then echo fake; exit 42; fi
exit 0
""")
    hermes.chmod(0o755)
    return bin_dir


def run_install(tmp_path: Path, hermes_rc: int, infino_rc: int) -> subprocess.CompletedProcess:
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "HOME": str(tmp_path / "caller-home"),
           "ANTHROPIC_API_KEY": "test", "INFINO_URL": "https://infino.invalid",
           "INFINO_API_KEY": "test", "INFINO_DATABASE": "acme",
           "HERMES_INSTALL_RC": str(hermes_rc), "INFINO_INSTALL_RC": str(infino_rc),
           "INSTALL_LOG": str(tmp_path / "installs.log")}
    return subprocess.run(["bash", str(tmp_path / "acme" / "4_run.sh"), "cloud", "run"],
                          env=env, capture_output=True, text=True)


def test_a_failed_hermes_install_is_not_marked_complete(tmp_path):
    acme = acme_copy(tmp_path)
    fake_installers(tmp_path)

    run = run_install(tmp_path, hermes_rc=1, infino_rc=0)

    assert run.returncode != 0
    assert not (acme / "runs" / "run" / "home.tpl" / ".installed").exists()


def test_a_failed_plugin_install_is_retried_on_the_next_run(tmp_path):
    acme = acme_copy(tmp_path)
    fake_installers(tmp_path)

    first = run_install(tmp_path, hermes_rc=0, infino_rc=1)

    assert first.returncode != 0
    home_tpl = acme / "runs" / "run" / "home.tpl"
    assert not (home_tpl / ".installed").exists()
    (acme / "runs" / "run" / "home" / "stale-file").write_text("left behind by the failed install")

    second = run_install(tmp_path, hermes_rc=0, infino_rc=0)

    assert second.returncode == 42  # the fake `hermes --version`, after install
    assert (home_tpl / "infino-installed").is_file()
    assert (home_tpl / ".installed").is_file()
    assert not (home_tpl / "stale-file").exists()
    assert (tmp_path / "installs.log").read_text().splitlines() == ["hermes", "infino", "hermes", "infino"]


def test_each_run_starts_from_the_path_hermes_was_installed_at(tmp_path):
    """Hermes records its install's absolute paths and refuses to start from a
    copy elsewhere, so the kept install is put back where it was made."""
    acme = acme_copy(tmp_path)
    fake_installers(tmp_path)

    run = run_install(tmp_path, hermes_rc=0, infino_rc=0)

    assert run.returncode == 42  # the fake `hermes --version`, after install
    run_home = acme / "runs" / "run" / "home"
    recorded = (acme / "runs" / "run" / "home.tpl" / "home-at-install").read_text().strip()
    assert recorded == str(run_home)
    assert (run_home / "home-at-install").read_text().strip() == recorded


def test_the_anthropic_provider_is_installed_with_hermes(tmp_path):
    acme = acme_copy(tmp_path)
    bin_dir = fake_installers(tmp_path)
    hermes = bin_dir / "hermes"
    hermes.write_text(hermes.read_text().replace("exit 0\n", 'echo "$*" >> "$INSTALL_LOG"\nexit 0\n'))

    run = run_install(tmp_path, hermes_rc=0, infino_rc=0)

    assert run.returncode == 42
    assert (tmp_path / "installs.log").read_text().splitlines() == ["hermes", "pm install --extra anthropic", "infino"]


def fake_hermes_with_gateway(bin_dir: Path) -> None:
    """A `hermes` whose chat leaves a gateway behind that keeps writing to the
    home, as Hermes's own does, until `hermes gateway stop`."""
    (bin_dir / "hermes").write_text("""#!/usr/bin/env bash
case "$1" in
  --version) echo fake ;;
  chat)
    echo chat >> "$INSTALL_LOG"
    mkdir -p "$HOME/.hermes"
    (while :; do date +%s%N > "$HOME/.hermes/gateway-$RANDOM"; sleep 0.01; done) > /dev/null 2>&1 < /dev/null &
    echo $! > "$HOME/.hermes/gateway.pid"
    echo answer ;;
  gateway)
    echo "gateway $2" >> "$INSTALL_LOG"
    [ "$2" = stop ] && kill "$(cat "$HOME/.hermes/gateway.pid")" ;;
esac
exit 0
""")


def run_files(tmp_path: Path, runs: int) -> subprocess.CompletedProcess:
    (tmp_path / "acme" / "data" / "files" / "mailbox").mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "HOME": str(tmp_path / "caller-home"),
           "ANTHROPIC_API_KEY": "test", "RUNS": str(runs), "HERMES_INSTALL_RC": "0", "INFINO_INSTALL_RC": "0",
           "INSTALL_LOG": str(tmp_path / "installs.log")}
    return subprocess.run(["bash", str(tmp_path / "acme" / "4_run.sh"), "files", "run"],
                          env=env, capture_output=True, text=True, timeout=60)


def test_the_gateway_a_chat_leaves_is_stopped_before_the_next_run(tmp_path):
    """`hermes chat` leaves a gateway writing to the home; resetting the home
    under it fails, so each run stops it before the next one starts."""
    acme = acme_copy(tmp_path)
    fake_hermes_with_gateway(fake_installers(tmp_path))

    run = run_files(tmp_path, runs=2)

    assert run.returncode == 0, run.stderr
    assert run.stdout.count("== run ") == 2
    assert (tmp_path / "installs.log").read_text().splitlines() == [
        "hermes", "chat", "gateway stop", "chat", "gateway stop"]
    pid = int((acme / "runs" / "run" / "home" / ".hermes" / "gateway.pid").read_text())
    assert subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode != 0


def test_a_home_that_cannot_be_reset_stops_the_run(tmp_path):
    acme = acme_copy(tmp_path)
    fake_hermes_with_gateway(fake_installers(tmp_path))
    assert run_files(tmp_path, runs=1).returncode == 0
    locked = acme / "runs" / "run" / "home" / "locked"
    (locked / "inner").mkdir(parents=True)
    (locked / "inner" / "file").write_text("x")
    (locked / "inner").chmod(0o500)
    try:
        run = run_files(tmp_path, runs=1)
    finally:
        (locked / "inner").chmod(0o700)

    assert run.returncode != 0
    assert "could not reset" in run.stderr
    assert (tmp_path / "installs.log").read_text().splitlines().count("chat") == 1


def fake_hermes_with_config(bin_dir: Path) -> None:
    """A `hermes` whose `config set` writes the key's last part to config.yaml
    as Hermes's own does (an empty value as ''), and whose chat answers."""
    (bin_dir / "hermes").write_text("""#!/usr/bin/env bash
case "$1" in
  --version) echo fake ;;
  config)
    mkdir -p "$HOME/.hermes"
    value=$4; [ -n "$value" ] || value="''"
    echo "    ${3##*.}: $value" >> "$HOME/.hermes/config.yaml" ;;
  chat) echo answer ;;
esac
exit 0
""")


def run_cloud(tmp_path: Path, ask: str | None) -> subprocess.CompletedProcess:
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "HOME": str(tmp_path / "caller-home"),
           "ANTHROPIC_API_KEY": "test", "INFINO_URL": "https://infino.invalid", "INFINO_API_KEY": "test",
           "INFINO_DATABASE": "acme", "HERMES_INSTALL_RC": "0", "INFINO_INSTALL_RC": "0",
           "INSTALL_LOG": str(tmp_path / "installs.log")}
    if ask is not None:
        env["ASK"] = ask
    return subprocess.run(["bash", str(tmp_path / "acme" / "4_run.sh"), "cloud", "run"],
                          env=env, capture_output=True, text=True, timeout=60)


def test_ask_off_leaves_infino_ask_out_and_on_is_the_default(tmp_path):
    acme = acme_copy(tmp_path)
    fake_hermes_with_config(fake_installers(tmp_path))
    config = acme / "runs" / "run" / "home" / ".hermes" / "config.yaml"

    on = run_cloud(tmp_path, ask=None)
    assert on.returncode == 0, on.stderr
    assert '    INFINO_MCP_ASK: "1"' in config.read_text().splitlines()
    on_out = sorted((acme / "runs" / "run").glob("cloud-*"))[-1]
    assert (on_out / "ask.txt").read_text().strip() == "infino_ask: on"

    time.sleep(1.1)  # each run's folder is named to the second
    off = run_cloud(tmp_path, ask="off")
    assert off.returncode == 0, off.stderr
    assert "INFINO_MCP_ASK" not in config.read_text()
    assert "INFINO_FLEET_URL" in config.read_text()
    off_out = sorted((acme / "runs" / "run").glob("cloud-*"))[-1]
    assert off_out != on_out
    assert (off_out / "ask.txt").read_text().strip() == "infino_ask: off"

    bad = run_cloud(tmp_path, ask="no")
    assert bad.returncode != 0
    assert "ASK is on or off" in bad.stderr


def prepare_files(tmp_path: Path, messages: list[dict], attachments: list[dict]) -> Path:
    acme = tmp_path / "acme"
    acme.mkdir()
    shutil.copy(ACME / "3_prepare.py", acme / "3_prepare.py")
    for table in ("messages", "attachments"):
        shutil.copytree(ACME / "tables" / table, acme / "tables" / table)
    joined = tmp_path / "joined"
    joined.mkdir()
    pq.write_table(pa.Table.from_pylist(messages), joined / "messages.parquet")
    pq.write_table(pa.Table.from_pylist(attachments), joined / "attachments.parquet")

    run = subprocess.run([sys.executable, str(acme / "3_prepare.py"), str(joined)],
                         capture_output=True, text=True)

    assert run.returncode == 0, run.stderr
    return acme / "data" / "files" / "mailbox"


def test_prepare_omits_empty_list_headers_and_keeps_non_empty_lists(tmp_path):
    sent_at = datetime(2026, 12, 10, 10, 5)
    messages = [
        {"message_id": "M-slack", "source": "slack", "thread_id": "S-1", "channel": "#deal-acme",
         "subject": None, "sender_name": "Ada", "sender_email": "ada@example.com", "recipients": [],
         "sent_at": sent_at, "body": "Paused.", "in_reply_to": None, "permalink": None, "attachment_ids": []},
        {"message_id": "M-gmail", "source": "gmail", "thread_id": "G-thread", "channel": "inbox",
         "subject": "Pilot", "sender_name": "Ada", "sender_email": "ada@example.com",
         "recipients": ["bob@example.com"], "sent_at": sent_at, "body": "Attached.",
         "in_reply_to": None, "permalink": None, "attachment_ids": ["A-file"]},
    ]
    attachments = [
        {"attachment_id": "A-file", "message_id": "M-gmail", "thread_id": "G-thread",
         "filename": "notes.txt", "mime": "text/plain", "sent_at": sent_at,
         "text": "Notes", "permalink": None},
    ]

    mailbox = prepare_files(tmp_path, messages, attachments)

    slack = (mailbox / "slack" / "deal-acme" / "2026-12-10T100500_M-slack.txt").read_text()
    gmail = (mailbox / "gmail" / "G-thread" / "2026-12-10T100500_M-gmail.txt").read_text()
    assert "To:" not in slack
    assert "Attachments:" not in slack
    assert "To: ['bob@example.com']" in gmail
    assert "Attachments: ['A-file']" in gmail

"""Behavioural checks for the Acme benchmark scripts."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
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
mkdir -p "\\$HOME"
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

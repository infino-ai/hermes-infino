"""The Acme benchmark's install is published only once both installers have succeeded."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

RUN_SH = Path(__file__).resolve().parent.parent / "benchmarks" / "acme" / "4_run.sh"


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
           "OPENROUTER_API_KEY": "test", "INFINO_URL": "https://infino.invalid",
           "INFINO_API_KEY": "test", "INFINO_DATABASE": "acme",
           "HERMES_INSTALL_RC": str(hermes_rc), "INFINO_INSTALL_RC": str(infino_rc),
           "INSTALL_LOG": str(tmp_path / "installs.log")}
    return subprocess.run(["bash", str(tmp_path / "acme" / "4_run.sh"), "cloud", "run"],
                          env=env, capture_output=True, text=True)


def test_a_failed_hermes_install_is_not_left_as_home_tpl(tmp_path):
    acme_copy(tmp_path)
    fake_installers(tmp_path)

    run = run_install(tmp_path, hermes_rc=1, infino_rc=0)

    assert run.returncode != 0
    assert not (tmp_path / "acme" / "runs" / "run" / "home.tpl").exists()


def test_a_failed_plugin_install_is_retried_on_the_next_run(tmp_path):
    acme = acme_copy(tmp_path)
    fake_installers(tmp_path)

    first = run_install(tmp_path, hermes_rc=0, infino_rc=1)

    assert first.returncode != 0
    assert not (acme / "runs" / "run" / "home.tpl").exists()

    second = run_install(tmp_path, hermes_rc=0, infino_rc=0)

    assert second.returncode == 42  # the fake `hermes --version`, after install
    assert (acme / "runs" / "run" / "home.tpl" / "infino-installed").is_file()
    assert (tmp_path / "installs.log").read_text().splitlines() == ["hermes", "infino", "hermes", "infino"]
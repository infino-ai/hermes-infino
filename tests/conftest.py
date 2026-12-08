"""Fixtures every test file uses: a quick settle window and stand-in model,
a fake platform, a profile home, and Hermes on Remote Config."""

from __future__ import annotations

import importlib.util
import os
import tempfile

# Importing one of Hermes's entry-point modules (run_agent, gateway.run: the
# teardowns the tests drive) points TMPDIR at <HERMES_HOME>/cache/scratch
# unless a temp variable is set (hermes_bootstrap), and pytest's temp homes
# would then sit inside the real Hermes home, which Hermes reads as part of
# its default profile. Pinned to the system's temp root before any Hermes
# import, as Hermes's own tests do, that hook leaves it alone.
os.environ.setdefault("TMPDIR", tempfile.gettempdir())

import pytest

from plugins.config_backends import remote as remote_config
from plugins.config_backends.remote import backend as remote_backend, credentials as remote_credentials

from hermes_infino import backend, embed, mirror, privacy, skills, traces

from .fake_platform import FakePlatform
from .helpers import REMOTE_CONFIG_STUB, TEAM_DB, TEST_SYNC_DELAY_S, fake_embed

# Every setting the plugin reads from the environment.
INFINO_ENV = ("INFINO_API_KEY", "INFINO_TEAM_DATABASE", "INFINO_URL", "INFINO_PERSONAL_DATABASE",
              "INFINO_AUTHOR", "INFINO_MCP_SERVER", "INFINO_NODE", "INFINO_CLIENT", "INFINO_TOOLS",
              "INFINO_PERSONAL_PROFILE", "INFINO_EMBED_TRANSCRIPTS", "INFINO_PERSONAL_JOBS", "INFINO_OWNER_ROUTES",
              "INFINO_FLEET_API_KEY", "INFINO_FLEET_TEAM_DATABASE", "INFINO_FLEET_URL")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    # The turn's gateway values (chats.session) fall back to the process environment, so a
    # suite run from inside a Hermes session (an agent's terminal) would see that session's
    # HERMES_SESSION_* values; each test starts outside any gateway turn, as in CI.
    for name in [n for n in os.environ if n.startswith("HERMES_SESSION_")]:
        monkeypatch.delenv(name)
    embed.use(fake_embed)
    # The CLI wraps what it prints to the terminal's width; tests that check
    # its words read them unwrapped, and the width tests set their own.
    monkeypatch.setenv("COLUMNS", "1000")
    monkeypatch.setattr(mirror, "SETTLE_MS", 0)
    monkeypatch.setattr(backend, "SETTLE_MS", 0)
    monkeypatch.setattr(backend, "SYNC_DELAY_S", TEST_SYNC_DELAY_S)
    backend._backends.clear()
    skills._loaded_at.clear()
    skills._refreshers.clear()  # a test's refresh thread stops once it is no longer the one
    skills._stamps.clear()
    privacy._sessions.clear()  # what one test noted about its sessions is not another's
    traces._started.clear()
    traces._buffers.clear()
    yield
    embed.use(None)
    backend._backends.clear()
    privacy._sessions.clear()
    traces._started.clear()
    traces._buffers.clear()


@pytest.fixture
def platform():
    fake = FakePlatform()
    yield fake
    fake.close()


@pytest.fixture
def home(monkeypatch, tmp_path):
    # Hermes refuses memory calls from a profile other than the one the provider was
    # initialized for, so the test's caller profile is the temporary home too.
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for name in INFINO_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture
def env(home, platform):
    """A profile signed in through its environment, as a deployment configures one."""
    home.setenv("INFINO_API_KEY", "test-key")
    home.setenv("INFINO_URL", platform.url)
    home.setenv("INFINO_TEAM_DATABASE", TEAM_DB)
    return home


@pytest.fixture
def remote(home, tmp_path):
    """Hermes on Remote Config, served by Hermes's own stand-in service."""
    spec = importlib.util.spec_from_file_location("hermes_remote_config_stub", REMOTE_CONFIG_STUB)
    stub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stub)
    with stub.StubPlane() as plane:
        for k, v in stub.remote_env(plane).items():
            home.setenv(k, v)
        home.setattr(remote_backend, "BOOT_RETRY_DELAYS", (0.0, 0.0))
        remote_config._reset_for_tests()
        remote_credentials._IDP_CACHE.clear()
        plane.home = tmp_path
        yield plane
        remote_config._reset_for_tests()
        remote_credentials._IDP_CACHE.clear()

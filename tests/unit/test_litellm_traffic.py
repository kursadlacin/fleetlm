"""Offline test for scripts/litellm_traffic.py (the real-LiteLLM canary driver).

We can't reach a live LiteLLM, so we monkeypatch urllib to assert the script's
behaviour deterministically and fast: it waits for readiness, creates each team,
generates a key per team (one WITHOUT an alias, to exercise the exporter's hash
fallback), and its load phases send authed chat completions to the known models.
Phase durations are shrunk so the test runs in well under a second.
"""

from __future__ import annotations

import importlib.util
import json
import os

import pytest

_SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "litellm_traffic.py",
)


def _load_module():
    spec = importlib.util.spec_from_file_location("litellm_traffic", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Resp:
    def __init__(self, payload=b"{}", status=200):
        self.status = status
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._payload


@pytest.fixture
def env(monkeypatch):
    """Returns (module, calls). urllib is faked; phases shrunk to be instant."""
    recorded = []

    def fake_urlopen(req, timeout=None):
        if isinstance(req, str):
            url, method, body, headers = req, "GET", None, {}
        else:
            url = req.full_url
            method = req.get_method()
            body = req.data
            headers = dict(req.header_items())  # preserve capitalisation
        recorded.append({"url": url, "method": method, "body": body, "headers": headers})
        if url.endswith("/team/new"):
            return _Resp(json.dumps({"team_id": "t-x"}).encode())
        if url.endswith("/key/generate"):
            return _Resp(json.dumps({"key": "sk-generated"}).encode())
        return _Resp(b"{}")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    mod = _load_module()
    return mod, recorded


def _bodies(calls, suffix):
    return [json.loads(c["body"]) for c in calls if c["url"].endswith(suffix) and c["body"]]


def test_wait_ready_returns_on_200(env):
    mod, _calls = env
    mod.wait_ready()  # fake returns 200 -> returns without raising


def test_make_keys_creates_teams_and_one_aliasless_key(env):
    mod, calls = env
    keys = mod._make_keys()
    assert keys == ["sk-generated"] * 3
    teams = _bodies(calls, "/team/new")
    key_bodies = _bodies(calls, "/key/generate")
    assert {t["team_alias"] for t in teams} == {"alpha", "beta", "gamma"}
    # Exactly one key (gamma) has no alias -> truncated-hash fallback path.
    assert sum(1 for k in key_bodies if "key_alias" not in k) == 1
    # Keys are scoped to both models.
    assert all(k["models"] == mod.MODELS for k in key_bodies)


def test_run_phase_sends_authed_chats_to_known_models(env):
    mod, calls = env
    mod._run_phase("t", concurrency=2, seconds=0.1, keys=["sk-a", "sk-b"])
    chats = [c for c in calls if c["url"].endswith("/v1/chat/completions")]
    assert chats, "phase must send at least one chat completion"
    for c in chats:
        assert json.loads(c["body"])["model"] in mod.MODELS
        assert c["headers"].get("Authorization") in ("Bearer sk-a", "Bearer sk-b")


def test_main_runs_all_phases(env, monkeypatch):
    mod, calls = env
    monkeypatch.setattr(mod, "PHASES", [("warmup", 2, 0.05), ("burst", 3, 0.05)])
    mod.main()
    assert any(c["url"].endswith("/v1/chat/completions") for c in calls)
    # Readiness probed, teams+keys created, then phases ran.
    assert any(c["url"].endswith("/health/readiness") for c in calls)
    assert len(_bodies(calls, "/team/new")) == 3

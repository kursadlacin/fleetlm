"""End-to-end tests for the mock HTTP servers (the app.py request handlers).

The render functions are unit-tested elsewhere; this exercises the actual served
surface — real sockets, real HTTP — so the thing `make up-dev` and the real
LiteLLM overlay depend on is proven: Prometheus can scrape /metrics, counters
advance over wall-clock time, /healthz works, and LiteLLM can route OpenAI
traffic to /v1/chat/completions and get a usage block to log as SpendLogs.
"""

from __future__ import annotations

import gc
import json
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

import pytest
from prometheus_client.parser import text_string_to_metric_families

from fleetlm.config import load_metrics_map
from fleetlm.mocks.dcgm.app import _build_handler as build_dcgm_handler
from fleetlm.mocks.dcgm.scenario import load_dcgm_scenario
from fleetlm.mocks.vllm.app import _build_handler as build_vllm_handler
from fleetlm.mocks.vllm.scenario import load_scenario

# Real sockets + the project-wide `filterwarnings=error` means a benign
# ResourceWarning from a worker socket being GC'd after teardown would escalate to
# an error. We join worker threads in serve() to avoid it, and ignore the one
# residual unraisable-socket warning here (it is GC timing, not a logic defect).
pytestmark = pytest.mark.filterwarnings(
    "ignore::pytest.PytestUnraisableExceptionWarning"
)


@contextmanager
def serve(handler):
    """Run a handler on an ephemeral localhost port; yield the base URL."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    # Join per-request worker threads on close so their sockets are released
    # before interpreter GC (deterministic teardown under filterwarnings=error).
    httpd.daemon_threads = False
    httpd.block_on_close = True
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        t.join(timeout=5)
        # Reclaim any lingering client/worker sockets WITHIN the test scope, so a
        # finalizer-time ResourceWarning can't escalate under filterwarnings=error.
        gc.collect()


def _get(url):
    """GET returning (status, body, content_type); HTTP errors are captured (and
    their socket closed) rather than raised, to avoid finalizer-time leaks."""
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read().decode(), r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode(), e.headers.get("Content-Type", "")
        finally:
            e.close()


def _post_json(url, body):
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.loads(r.read() or b"{}")


def _post_raw(url, raw: bytes):
    """POST raw bytes; return (status, body) — captures HTTPError status too."""
    req = urllib.request.Request(url, data=raw, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode()
        finally:
            e.close()


def _samples(text):
    out = {}
    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            out[(s.name, frozenset(s.labels.items()))] = s.value
    return out


@pytest.fixture(scope="module")
def mm(config_dir):
    return load_metrics_map(str(config_dir / "metrics_map.yml"))


# --------------------------- vLLM mock server -------------------------------


@pytest.fixture()
def vllm_url(mm):
    # Start "5s ago" so counters are already non-zero on the first scrape.
    handler = build_vllm_handler(mm, "mock-llama-8b", load_scenario("healthy"), time.monotonic() - 5)
    with serve(handler) as base:
        yield base


def test_vllm_healthz(vllm_url):
    status, body, _ = _get(vllm_url + "/healthz")
    assert status == 200 and body.strip() == "ok"


def test_vllm_metrics_scrapeable_and_labeled(vllm_url):
    status, body, ctype = _get(vllm_url + "/metrics")
    assert status == 200
    assert ctype.startswith("text/plain")
    samples = _samples(body)  # raises if Prometheus couldn't parse it
    key = ("vllm:num_requests_running", frozenset([("model_name", "mock-llama-8b"), ("engine", "0")]))
    assert key in samples


def test_vllm_counters_advance_over_time(vllm_url):
    label = frozenset([("model_name", "mock-llama-8b"), ("engine", "0")])
    first = _samples(_get(vllm_url + "/metrics")[1])[("vllm:generation_tokens_total", label)]
    time.sleep(0.2)
    second = _samples(_get(vllm_url + "/metrics")[1])[("vllm:generation_tokens_total", label)]
    assert second > first, "generation token counter must increase with elapsed time"


def test_vllm_openai_models_and_chat(vllm_url):
    status, body, _ = _get(vllm_url + "/v1/models")
    assert status == 200
    listed = {m["id"] for m in json.loads(body)["data"]}
    assert "mock-llama-8b" in listed

    status, resp = _post_json(
        vllm_url + "/v1/chat/completions",
        {"model": "mock-llama-8b", "messages": [{"role": "user", "content": "hi there"}]},
    )
    assert status == 200
    # A usage block is what LiteLLM persists as SpendLogs tokens.
    usage = resp["usage"]
    assert usage["prompt_tokens"] > 0
    assert usage["completion_tokens"] > 0
    assert resp["choices"][0]["message"]["role"] == "assistant"


def test_vllm_text_completion(vllm_url):
    status, resp = _post_json(
        vllm_url + "/v1/completions", {"model": "mock-llama-8b", "prompt": "once upon a time"}
    )
    assert status == 200
    assert resp["object"] == "text_completion"
    assert resp["usage"]["prompt_tokens"] > 0
    assert resp["usage"]["completion_tokens"] > 0
    assert resp["choices"][0]["text"]


def test_vllm_invalid_json_post_is_400(vllm_url):
    status, _body = _post_raw(vllm_url + "/v1/chat/completions", b"{not valid json")
    assert status == 400


def test_vllm_inference_latency_is_applied(monkeypatch, mm):
    """With latency_ms>0 the handler sleeps to simulate generation time (so
    concurrent requests overlap). Patch sleep so the test is instant but the path
    is exercised."""
    from fleetlm.mocks.vllm import app as vapp

    slept = []
    monkeypatch.setattr(vapp.time, "sleep", lambda s: slept.append(s))
    handler = vapp._build_handler(mm, "m", load_scenario("healthy"), time.monotonic(), latency_ms=500)
    with serve(handler) as base:
        status, resp = _post_json(
            base + "/v1/chat/completions", {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
        )
    assert status == 200 and resp["usage"]["completion_tokens"] > 0
    assert slept and slept[0] > 0  # the jittered generation delay was applied


def test_vllm_unknown_post_path_404(vllm_url):
    status, _body = _post_raw(vllm_url + "/v1/embeddings", b"{}")
    assert status == 404


def test_vllm_unknown_path_404(vllm_url):
    status, _body, _ct = _get(vllm_url + "/nope")
    assert status == 404


# --------------------------- DCGM mock server -------------------------------


@pytest.fixture()
def dcgm_url(mm):
    handler = build_dcgm_handler(mm, load_dcgm_scenario("dcgm_dev_fleet"))
    with serve(handler) as base:
        yield base


def test_dcgm_healthz(dcgm_url):
    status, body, _ = _get(dcgm_url + "/healthz")
    assert status == 200 and body.strip() == "ok"


def test_dcgm_metrics_scrapeable(dcgm_url):
    status, body, ctype = _get(dcgm_url + "/metrics")
    assert status == 200 and ctype.startswith("text/plain")
    names = {name for (name, _labels) in _samples(body)}
    assert "DCGM_FI_PROF_PIPE_TENSOR_ACTIVE" in names
    assert "DCGM_FI_DEV_GPU_TEMP" in names


def test_dcgm_unknown_path_404(dcgm_url):
    status, _body, _ct = _get(dcgm_url + "/nope")
    assert status == 404


# --------------------------- main() bootstraps ------------------------------


class _FakeServer:
    """Stands in for ThreadingHTTPServer: records the bind addr + handler and
    breaks serve_forever immediately so main() doesn't block."""

    last = {}

    def __init__(self, addr, handler):
        _FakeServer.last = {"addr": addr, "handler": handler}

    def serve_forever(self):
        raise KeyboardInterrupt

    def shutdown(self):
        _FakeServer.last["shutdown"] = True


def test_vllm_main_boots_and_shuts_down(monkeypatch, config_dir):
    from fleetlm.mocks.vllm import app as vapp

    monkeypatch.setattr(vapp, "ThreadingHTTPServer", _FakeServer)
    monkeypatch.setenv("VLLM_MOCK_PORT", "0")
    monkeypatch.setenv("VLLM_MOCK_SCENARIO", "healthy")
    monkeypatch.setenv("VLLM_MOCK_METRICS_MAP", str(config_dir / "metrics_map.yml"))
    vapp.main()  # serve_forever raises -> KeyboardInterrupt -> shutdown()
    assert _FakeServer.last["addr"][1] == 0
    assert _FakeServer.last.get("shutdown") is True


def test_dcgm_main_boots_and_shuts_down(monkeypatch, config_dir):
    from fleetlm.mocks.dcgm import app as dapp

    monkeypatch.setattr(dapp, "ThreadingHTTPServer", _FakeServer)
    monkeypatch.setenv("DCGM_MOCK_PORT", "0")
    monkeypatch.setenv("DCGM_MOCK_SCENARIO", "dcgm_dev_fleet")
    monkeypatch.setenv("DCGM_MOCK_METRICS_MAP", str(config_dir / "metrics_map.yml"))
    dapp.main()
    assert _FakeServer.last["addr"][1] == 0
    assert _FakeServer.last.get("shutdown") is True

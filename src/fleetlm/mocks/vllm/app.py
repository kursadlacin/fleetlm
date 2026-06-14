"""HTTP entrypoint for the vLLM mock.

Serves /metrics (vLLM-format, scenario-driven) and /healthz. One process == one
simulated vLLM instance serving one model, mirroring the real per-instance scrape
model. Configure via environment:

    VLLM_MOCK_MODEL     model_name label to emit            (default: mock-model)
    VLLM_MOCK_SCENARIO  scenario name or path               (default: healthy)
    VLLM_MOCK_PORT      port to listen on                   (default: 8000)
    VLLM_MOCK_METRICS_MAP  path to metrics_map.yml          (default: config/metrics_map.yml)
    VLLM_MOCK_LATENCY_MS   simulated per-request gen time   (default: 0 = instant)
"""

from __future__ import annotations

import json
import os
import random
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ...config.loader import load_metrics_map
from .completions import list_models, make_chat_completion, make_text_completion
from .render import render
from .scenario import load_scenario

_DEFAULT_MAP = os.path.join(os.getcwd(), "config", "metrics_map.yml")


def _build_handler(mm, model, scenario, started_monotonic, latency_ms=0):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (stdlib naming)
            path = self.path.split("?")[0].rstrip("/")
            if path in ("/healthz", "/health"):
                self._respond(200, "ok\n", "text/plain")
                return
            if path == "/metrics" or self.path == "/":
                elapsed = time.monotonic() - started_monotonic
                self._respond(200, render(mm, model, scenario, elapsed), "text/plain; version=0.0.4")
                return
            # OpenAI-compatible: model listing (LiteLLM may probe this).
            if path == "/v1/models":
                self._respond(200, json.dumps(list_models([model])), "application/json")
                return
            self._respond(404, "not found\n", "text/plain")

        def do_POST(self):  # noqa: N802
            # OpenAI-compatible inference, so LiteLLM (hosted_vllm/...) can route
            # real traffic here with no GPU and log real SpendLogs from `usage`.
            path = self.path.split("?")[0].rstrip("/")
            length = int(self.headers.get("Content-Length", 0) or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                self._respond(400, '{"error":"invalid json"}', "application/json")
                return
            req_model = body.get("model") or model
            if path == "/v1/chat/completions":
                resp = make_chat_completion(req_model, body.get("messages"))
            elif path == "/v1/completions":
                resp = make_text_completion(req_model, body.get("prompt", ""))
            else:
                self._respond(404, '{"error":"not found"}', "application/json")
                return
            # Simulate generation time (jittered) so concurrent requests genuinely
            # overlap in time — this is what makes SpendLogs intervals (and thus the
            # exporter's peak-concurrency metric) reflect real parallelism.
            if latency_ms > 0:
                time.sleep(random.uniform(0.5, 1.5) * latency_ms / 1000.0)
            self._respond(200, json.dumps(resp), "application/json")

        def _respond(self, code, body, content_type):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # silence per-request logging
            pass

    return Handler


def main() -> None:
    model = os.environ.get("VLLM_MOCK_MODEL", "mock-model")
    scenario_name = os.environ.get("VLLM_MOCK_SCENARIO", "healthy")
    port = int(os.environ.get("VLLM_MOCK_PORT", "8000"))
    map_path = os.environ.get("VLLM_MOCK_METRICS_MAP", _DEFAULT_MAP)

    latency_ms = int(os.environ.get("VLLM_MOCK_LATENCY_MS", "0"))
    mm = load_metrics_map(map_path)
    scenario = load_scenario(scenario_name)
    handler = _build_handler(mm, model, scenario, time.monotonic(), latency_ms=latency_ms)

    httpd = ThreadingHTTPServer(("0.0.0.0", port), handler)
    print(
        f"[vllm-mock] model={model!r} scenario={scenario.name!r} on :{port} "
        f"(/metrics + OpenAI /v1/chat/completions)",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:  # pragma: no cover
        httpd.shutdown()


if __name__ == "__main__":  # pragma: no cover
    main()

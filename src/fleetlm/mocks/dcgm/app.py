"""HTTP entrypoint for the DCGM mock. Serves /metrics and /healthz.

Environment:
    DCGM_MOCK_SCENARIO     scenario name or path        (default: dcgm_dev_fleet)
    DCGM_MOCK_PORT         port to listen on            (default: 9400)
    DCGM_MOCK_METRICS_MAP  path to metrics_map.yml      (default: config/metrics_map.yml)
"""

from __future__ import annotations

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ...config.loader import load_metrics_map
from .render import render
from .scenario import load_dcgm_scenario

_DEFAULT_MAP = os.path.join(os.getcwd(), "config", "metrics_map.yml")


def _build_handler(mm, scenario):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.rstrip("/") in ("/healthz", "/health"):
                self._respond(200, "ok\n", "text/plain")
                return
            if self.path.split("?")[0].rstrip("/") == "/metrics" or self.path == "/":
                self._respond(200, render(mm, scenario), "text/plain; version=0.0.4")
                return
            self._respond(404, "not found\n", "text/plain")

        def _respond(self, code, body, content_type):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return Handler


def main() -> None:
    scenario_name = os.environ.get("DCGM_MOCK_SCENARIO", "dcgm_dev_fleet")
    port = int(os.environ.get("DCGM_MOCK_PORT", "9400"))
    map_path = os.environ.get("DCGM_MOCK_METRICS_MAP", _DEFAULT_MAP)

    mm = load_metrics_map(map_path)
    scenario = load_dcgm_scenario(scenario_name)
    handler = _build_handler(mm, scenario)

    httpd = ThreadingHTTPServer(("0.0.0.0", port), handler)
    print(f"[dcgm-mock] scenario={scenario.name!r} gpus={len(scenario.gpus)} on :{port}/metrics", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:  # pragma: no cover
        httpd.shutdown()


if __name__ == "__main__":  # pragma: no cover
    main()

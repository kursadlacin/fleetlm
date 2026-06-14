#!/usr/bin/env python3
"""Drive PHASED CONCURRENT traffic through the LiteLLM verification stack so it
writes real SpendLogs with genuine overlap. Stdlib only.

Steps: wait for readiness -> create teams + virtual keys (one WITHOUT an alias,
to exercise the truncated-hash fallback) -> run load phases with increasing
concurrency (warmup -> steady -> burst). The phases make the machine's peak
parallel-request count rise and fall, so the exporter's
`litellm_concurrent_requests_peak` (and Grafana max/min over the run) is meaningful.

Env: LITELLM_URL (default http://localhost:4000), LITELLM_MASTER_KEY
(default sk-master-1234).
"""

from __future__ import annotations

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request

URL = os.environ.get("LITELLM_URL", "http://localhost:4000").rstrip("/")
MASTER = os.environ.get("LITELLM_MASTER_KEY", "sk-master-1234")
MODELS = ["mock-llama-8b", "mock-qwen-7b"]

# (name, concurrency, seconds) — concurrency rises then we let it fall, so the
# peak-parallel metric has a clear max (burst) and min (warmup).
PHASES = [("warmup", 3, 25), ("steady", 10, 25), ("burst", 24, 25)]

# (team_alias, key_alias or None)
KEYS = [("alpha", "alpha-app"), ("beta", "beta-batch"), ("gamma", None)]

_PROMPTS = [
    "Summarise the quarterly results.",
    "Translate this paragraph to German.",
    "Write a short poem about GPUs.",
    "Explain KV cache to a manager.",
    "List three risks of this approach in detail please.",
]


def _api(method, path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(URL + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read() or b"{}")


def wait_ready(timeout=180):
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(URL + "/health/readiness", timeout=5) as r:
                if r.status == 200:
                    print(f"[traffic] LiteLLM ready at {URL}")
                    return
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
        time.sleep(3)
    raise SystemExit(f"LiteLLM not ready after {timeout}s (last: {last})")


def _make_keys():
    keys = []
    for team_alias, key_alias in KEYS:
        team_id = _api("POST", "/team/new", MASTER, {"team_alias": team_alias}).get("team_id")
        body = {"team_id": team_id, "models": MODELS}
        if key_alias:
            body["key_alias"] = key_alias
        keys.append(_api("POST", "/key/generate", MASTER, body)["key"])
        print(f"[traffic] key for team={team_alias} alias={key_alias or '(none)'}")
    return keys


def _run_phase(name, concurrency, seconds, keys):
    stop = threading.Event()
    counts = [0] * concurrency

    def worker(i):
        rng = random.Random(i * 101 + 7)
        key = keys[i % len(keys)]
        while not stop.is_set():
            try:
                _api(
                    "POST",
                    "/v1/chat/completions",
                    key,
                    {"model": rng.choice(MODELS), "messages": [{"role": "user", "content": rng.choice(_PROMPTS)}]},
                )
                counts[i] += 1
            except urllib.error.HTTPError as e:
                if not stop.is_set():
                    print(f"[traffic] {name}: HTTP {e.code}")
            except Exception:  # noqa: BLE001 - keep the phase going
                pass

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(concurrency)]
    t0 = time.time()
    for t in threads:
        t.start()
    time.sleep(seconds)
    stop.set()
    for t in threads:
        t.join(timeout=10)
    total = sum(counts)
    print(f"[traffic] phase={name:7s} concurrency={concurrency:2d} {seconds}s -> {total} reqs ({total/seconds:.1f}/s)")


def main():
    wait_ready()
    keys = _make_keys()
    for name, concurrency, seconds in PHASES:
        _run_phase(name, concurrency, seconds, keys)
    print("[traffic] done. Real SpendLogs (with overlap) are now in LiteLLM's DB.")


if __name__ == "__main__":
    main()

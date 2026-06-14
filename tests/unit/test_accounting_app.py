"""Smoke test for the accounting exporter entrypoint (app.main()).

main() is thin glue but it's the PRODUCTION entrypoint and was entirely untested.
We monkeypatch the registry, the HTTP server, and the sleep loop so it wires up
and "serves" without a DB, a socket, or an infinite loop.
"""

from __future__ import annotations

import pytest

from fleetlm.accounting import app
from fleetlm.accounting.collector import AccountingCollector


class _RecordingRegistry:
    def __init__(self):
        self.registered = []

    def register(self, collector):
        self.registered.append(collector)


def test_main_builds_config_registers_collector_and_serves(monkeypatch):
    rec = _RecordingRegistry()
    served = {}

    monkeypatch.setattr(app, "REGISTRY", rec)
    monkeypatch.setattr(app, "start_http_server", lambda port: served.__setitem__("port", port))

    def _stop(_seconds):  # break the `while True: sleep` loop immediately
        raise KeyboardInterrupt

    monkeypatch.setattr(app.time, "sleep", _stop)
    monkeypatch.setenv("LITELLM_DB_DSN", "postgresql://u:p@h:5432/db")
    monkeypatch.setenv("ACCT_EXPORTER_PORT", "9199")

    app.main()  # returns cleanly via the KeyboardInterrupt handler

    assert served["port"] == 9199
    assert len(rec.registered) == 1
    assert isinstance(rec.registered[0], AccountingCollector)


def test_main_requires_dsn(monkeypatch):
    monkeypatch.delenv("LITELLM_DB_DSN", raising=False)
    monkeypatch.setattr(app, "start_http_server", lambda port: None)
    with pytest.raises(ValueError):
        app.main()

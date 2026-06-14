"""fleetlm: on-prem observability for vLLM, LiteLLM accounting and GPU fleet.

This package is intentionally split so the lightweight pieces (config parsing,
mocks) carry no heavy runtime dependencies, while the accounting exporter pulls
in DB/metrics libraries via the ``exporter`` extra. See CLAUDE.md for the map.
"""

__version__ = "0.1.0"

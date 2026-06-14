"""Mock metric servers (vLLM, DCGM) for offline verification.

These exist solely so the entire observability stack can run and be tested with
NO real GPU/vLLM/DCGM. They emit the same metric names (sourced from
config/metrics_map.yml) the real systems do, driven by named scenarios under
mocks/scenarios/. Never deploy these to production.
"""

import os


def scenario_dir() -> str:
    """Directory holding named scenarios.

    Resolved from the working directory (repo root in dev, /app in the
    container) rather than the module path, so it works whether the package runs
    from source or pip-installed. Overridable via MOCK_SCENARIO_DIR.
    """
    return os.environ.get(
        "MOCK_SCENARIO_DIR", os.path.join(os.getcwd(), "mocks", "scenarios")
    )

"""Configuration error type shared across loaders."""

from __future__ import annotations


class ConfigError(ValueError):
    """Raised when a configuration file is missing, malformed, or incomplete.

    The message is meant to be actionable for the operator on the internal
    network (it names the file and the offending key), since they cannot ask
    the original author and have no live system to probe.
    """

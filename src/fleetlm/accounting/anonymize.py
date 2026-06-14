"""Key anonymisation. KVKK/PII first: real API keys never reach a metric label.

In LiteLLM_SpendLogs the `api_key` column is already a hash of the real key, so
a truncated version is safe to display when no human-friendly key_alias exists.
"""

from __future__ import annotations


def display_key(api_key: str, key_alias: str, hash_display_chars: int = 12) -> str:
    """Return a safe, low-cardinality label for a consumer key.

    Prefer the human-set key_alias; otherwise a short prefix of the (already
    hashed) api_key. Never returns the raw key.
    """
    alias = (key_alias or "").strip()
    if alias:
        return alias
    h = (api_key or "").strip()
    if not h:
        return "unknown"
    chars = max(4, int(hash_display_chars))
    # Strip a common "sk-" style prefix before truncating, for readability.
    body = h[3:] if h.startswith("sk-") else h
    return "key-" + body[:chars]

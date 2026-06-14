"""Unit tests for the mock's OpenAI-compatible completion responses.

These guarantee the shape LiteLLM needs (choices + a `usage` block it reads token
counts from) and that usage VARIES — so the real-LiteLLM traffic produces varied,
realistic SpendLogs rather than identical ones.
"""

from __future__ import annotations

import random

from fleetlm.mocks.vllm.completions import (
    list_models,
    make_chat_completion,
    make_text_completion,
)


def test_chat_completion_shape_and_usage_consistency():
    r = make_chat_completion("llama-3.1-8b", [{"role": "user", "content": "hello there world"}])
    assert r["object"] == "chat.completion"
    assert r["model"] == "llama-3.1-8b"
    assert r["id"].startswith("chatcmpl-")
    msg = r["choices"][0]["message"]
    assert msg["role"] == "assistant" and msg["content"]
    u = r["usage"]
    assert u["prompt_tokens"] >= 1 and u["completion_tokens"] >= 1
    assert u["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"]


def test_usage_varies_across_calls():
    # Different rng seeds -> different completion sizes (realistic spend spread).
    sizes = {
        make_chat_completion("m", [{"role": "user", "content": "hi"}], rng=random.Random(s))[
            "usage"
        ]["completion_tokens"]
        for s in range(8)
    }
    assert len(sizes) > 1, "completion token counts should vary across calls"


def test_seeded_rng_is_deterministic():
    a = make_chat_completion("m", [{"role": "user", "content": "x"}], rng=random.Random(42))
    b = make_chat_completion("m", [{"role": "user", "content": "x"}], rng=random.Random(42))
    assert a["usage"] == b["usage"]
    assert a["choices"][0]["message"]["content"] == b["choices"][0]["message"]["content"]


def test_text_completion_shape():
    r = make_text_completion("qwen2.5-7b", "summarise this please", rng=random.Random(1))
    assert r["object"] == "text_completion"
    assert r["choices"][0]["text"]
    assert r["usage"]["total_tokens"] >= 2


def test_list_models():
    out = list_models(["a", "b"])
    assert out["object"] == "list"
    assert [m["id"] for m in out["data"]] == ["a", "b"]

"""OpenAI-compatible completion responses for the vLLM mock.

Lets the mock stand in for a real vLLM inference server so LiteLLM can route
requests to it (registered as `hosted_vllm/...`) WITHOUT a GPU or a model. Each
call returns a different fake answer with a realistic, VARYING `usage` block —
LiteLLM derives token counts (and therefore spend / SpendLogs rows) straight from
`usage`, so varied usage makes the accounting data realistic.

Pure functions (the HTTP layer lives in app.py); an injectable rng keeps them
deterministic under test.
"""

from __future__ import annotations

import random
import time
import uuid
from typing import Dict, List, Optional

_WORDS = (
    "the model returns a plausible answer with varied length and token counts so "
    "downstream accounting sees realistic spend this is a mock vLLM response not a "
    "real language model output but it is shaped exactly like one for testing"
).split()


def _gen_text(rng: random.Random, min_w: int = 8, max_w: int = 120) -> str:
    n = rng.randint(min_w, max_w)
    return " ".join(rng.choice(_WORDS) for _ in range(n))


def _count_tokens(text: str) -> int:
    # ~1 token per whitespace word — plenty for a mock; LiteLLM uses usage as-is.
    return max(1, len(text.split()))


def _prompt_tokens(parts: List[str]) -> int:
    return max(1, len(" ".join(parts).split()))


def make_chat_completion(
    model: str, messages: Optional[List[Dict]], rng: Optional[random.Random] = None
) -> Dict:
    rng = rng or random
    content = _gen_text(rng)
    completion_tokens = _count_tokens(content)
    prompt = [str(m.get("content", "")) for m in (messages or []) if isinstance(m, dict)]
    prompt_tokens = _prompt_tokens(prompt)
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex[:24],
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def make_text_completion(
    model: str, prompt: str, rng: Optional[random.Random] = None
) -> Dict:
    rng = rng or random
    content = _gen_text(rng)
    completion_tokens = _count_tokens(content)
    prompt_tokens = _prompt_tokens([str(prompt or "")])
    return {
        "id": "cmpl-" + uuid.uuid4().hex[:24],
        "object": "text_completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "text": content, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def list_models(models: List[str]) -> Dict:
    return {
        "object": "list",
        "data": [{"id": m, "object": "model", "owned_by": "vllm-mock"} for m in models],
    }

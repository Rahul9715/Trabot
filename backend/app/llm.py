"""LLM synthesis layer: NVIDIA NIM (OpenAI-compatible) preferred, OpenAI fallback.
Research evidence comes from SearXNG; the model only summarises what it is given."""
from .config import (NVIDIA_API_KEY, NVIDIA_BASE_URL, NVIDIA_MODEL,
                     OPENAI_API_KEY, OPENAI_MODEL)


def provider() -> str | None:
    if NVIDIA_API_KEY:
        return "nvidia"
    if OPENAI_API_KEY:
        return "openai"
    return None


def model_name() -> str | None:
    p = provider()
    return NVIDIA_MODEL if p == "nvidia" else OPENAI_MODEL if p == "openai" else None


def complete(system: str, user: str, max_tokens: int = 1800, temperature: float = 0.2) -> str:
    p = provider()
    if p is None:
        raise RuntimeError("No LLM configured: set NVIDIA_API_KEY (or OPENAI_API_KEY).")
    from openai import OpenAI
    if p == "nvidia":
        client = OpenAI(api_key=NVIDIA_API_KEY, base_url=NVIDIA_BASE_URL, timeout=60)
        model = NVIDIA_MODEL
    else:
        client = OpenAI(api_key=OPENAI_API_KEY, timeout=60)
        model = OPENAI_MODEL
    kw = {"max_completion_tokens": max_tokens} if p == "openai" else {"max_tokens": max_tokens, "temperature": temperature}
    r = client.chat.completions.create(
        model=model, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], **kw)
    return r.choices[0].message.content or ""


SYSTEM = ("You are a rigorous Indian-markets research analyst. Use ONLY the numbered sources provided. "
          "Cite sources inline as [n]. Separate verified facts, interpretation and uncertainty. "
          "Never invent prices, FII/DII figures, or probabilities; say 'not in sources' when data is missing. "
          "End with a one-line directional bias (bullish/bearish/neutral/unclear) and what would invalidate it.")


def synthesize(task: str, sources_text: str, extra: str = "") -> str:
    return complete(SYSTEM, f"{task}\n\n{extra}\n\nSOURCES:\n{sources_text}")

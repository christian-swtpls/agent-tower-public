"""What token use would cost at the providers' API list prices: an estimate, so sessions can be compared.

Not money spent: a Claude or ChatGPT subscription is not billed per token. Left out: fast mode, batch and regional
prices, paid server tools (web search). USD per million tokens, standard tier, checked 2026-12-15 on
https://platform.claude.com/docs/en/about-claude/pricing and https://developers.openai.com/api/docs/pricing.
A model that is not listed has no known price and is shown as that, never as free: add it here. Models used
through opencode fall back on opencode's copy of the models.dev catalog (its own prices, free models at 0).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import NamedTuple

PARTS = ("input", "cache_write", "cache_read", "output")


class Price(NamedTuple):
    input: float
    cache_read: float
    output: float
    long_over: int = 0        # a request with a longer prompt (cached part included) costs more:
    long_input: float = 1     # its input and cache prices times this
    long_output: float = 1    # its output price times this


WRITE_5M, WRITE_1H = 1.25, 2   # cache writes, times the input price (both providers; OpenAI: 30 minutes and 12 hours)


def _gpt(input: float, cache_read: float, output: float) -> Price:
    return Price(input, cache_read, output, 272_000, 2, 1.5)


PRICES = {
    "claude-fable-5-2": Price(8, 0.20, 40),
    "claude-mythos-5-2": Price(8, 0.20, 40),
    "claude-fable-5-1": Price(10, 0.25, 50),
    "claude-mythos-5-1": Price(10, 0.25, 50),
    "claude-fable-5": Price(10, 1, 50),
    "claude-mythos-5": Price(10, 1, 50),
    "claude-opus-5-5": Price(4, 0.20, 20),
    "claude-opus-5": Price(5, 0.50, 25),
    "claude-opus-4-8": Price(5, 0.50, 25),
    "claude-opus-4-7": Price(5, 0.50, 25),
    "claude-opus-4-6": Price(5, 0.50, 25),
    "claude-opus-4-5": Price(5, 0.50, 25),
    "claude-sonnet-5-5": Price(2, 0.10, 10),
    "claude-sonnet-5": Price(2, 0.20, 10),
    "claude-sonnet-4-6": Price(3, 0.30, 15),
    "claude-sonnet-4-5": Price(3, 0.30, 15),
    "claude-haiku-5-5": Price(0.10, 0.01, 0.50, 100_000, 5, 5),
    "claude-haiku-4-5": Price(1, 0.10, 5),
    "gpt-6.3-astra": _gpt(8, 0.40, 40),
    "gpt-6.2-astra": _gpt(8, 0.40, 40),
    "gpt-6-astra": _gpt(10, 1, 50),
    "gpt-6.2-sol": _gpt(2, 0.10, 10),
    "gpt-6.1-sol": _gpt(2, 0.10, 10),
    "gpt-6-sol": _gpt(2, 0.20, 10),
    "gpt-6.1-terra": _gpt(1, 0.05, 5),
    "gpt-6-luna": _gpt(0.10, 0.01, 0.50),
    "gpt-5.6-sol": _gpt(5, 0.50, 30),
    "gpt-5.6-terra": _gpt(2, 0.20, 12),
    "gpt-5.6-luna": _gpt(0.20, 0.02, 1.20),
    "gpt-5.5": _gpt(5, 0.50, 30),
    "gpt-5.4": _gpt(2.50, 0.25, 15),
    "gpt-5.4-mini": Price(0.75, 0.075, 4.50),
    "gpt-5.3-codex": Price(1.75, 0.175, 14),
    "gpt-5.2": Price(1.75, 0.175, 14),
}


OPENCODE_MODELS = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "opencode/models.json"
_catalog: list = [None, {}]   # [mtime, model id -> Price]


def catalog_prices() -> dict[str, Price]:
    """Model id -> price from opencode's models.dev catalog; opencode's own provider first (Zen models, free ones
    at 0), then the first provider that lists the model. Read again only when opencode refreshes the file."""
    try:
        mtime = OPENCODE_MODELS.stat().st_mtime
        if _catalog[0] != mtime:
            data = json.loads(OPENCODE_MODELS.read_text())
            found: dict[str, Price] = {}
            providers = sorted(data.items(), key=lambda item: item[0] != "opencode")
            for _, provider in providers:
                for model, info in ((provider or {}).get("models") or {}).items():
                    cost = (info or {}).get("cost")
                    if model not in found and isinstance(cost, dict) and "input" in cost and "output" in cost:
                        found[model] = Price(float(cost["input"]), float(cost.get("cache_read", cost["input"])),
                                             float(cost["output"]))
            _catalog[:] = [mtime, found]
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
    return _catalog[1]


def price(model: str) -> Price | None:
    """Its list price; a snapshot date (-20251101) or a context mark ([1m]) does not change it. A model only
    opencode knows (stored by its id, without the provider) gets the price opencode's catalog gives it."""
    plain = re.sub(r"(\[\w+\]|-\d{8}|-\d{4}-\d\d-\d\d)+$", "", model)
    return PRICES.get(plain) or catalog_prices().get(model) or catalog_prices().get(plain)


def cost(model: str, used) -> dict[str, float] | None:
    """USD per part of `used` (a token_usage row or sum: one model, best one hour); None if the price is unknown.

    The longer-prompt price goes by the average prompt of the row's replies: single requests are not stored."""
    p = price(model)
    if not p:
        return None
    prompt = used["input"] + used["cache_write"] + used["cache_read"]
    long = p.long_over and prompt > p.long_over * max(1, used["replies"])
    into, out = (p.long_input, p.long_output) if long else (1, 1)
    hour = min(used["cache_write_1h"], used["cache_write"])
    return {"input": used["input"] * p.input * into / 1e6,
            "cache_write": (hour * WRITE_1H + (used["cache_write"] - hour) * WRITE_5M) * p.input * into / 1e6,
            "cache_read": used["cache_read"] * p.cache_read * into / 1e6,
            "output": used["output"] * p.output * out / 1e6}

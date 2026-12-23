"""The Gemini models the vision check and the prompt replay ask for, in fallback order.

One place for the list. `TORQUE_GEMINI_MODELS` (comma-separated model IDs) replaces the
default for a run, so a retired or unavailable model is swapped without a code change.
A name that is not a plain model ID (letters, digits, `.`, `_`, `-`, starting with a
letter or digit) is left out; when none is left, the default applies.
"""

from __future__ import annotations

import os
import re
from typing import Mapping

GEMINI_MODELS_ENV = "TORQUE_GEMINI_MODELS"
# On 23 December 2026 both models answered all six made-up tasks correctly.
# Each also answered one of those tasks correctly through the Gemini program.
# Not tried: real screenshots, Windows, harder tasks. The old names were switched off or are previews.
DEFAULT_GEMINI_MODELS: tuple[str, ...] = ("gemini-4-hydrogen", "gemini-4-neon")
GEMINI_TRUST_MESSAGE = (
    "The Gemini program does not trust this folder. Open `gemini` there once and trust it, "
    "or set GEMINI_CLI_TRUST_WORKSPACE=true for this run."
)
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def gemini_models(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The models to try, in order: `TORQUE_GEMINI_MODELS` when it names any, else the default."""
    raw = (os.environ if env is None else env).get(GEMINI_MODELS_ENV, "")
    names = tuple(name.strip() for name in raw.split(","))
    chosen = tuple(name for name in names if _MODEL_ID.match(name))
    return chosen or DEFAULT_GEMINI_MODELS


def after_others(model: str, models: tuple[str, ...]) -> str:
    """What a result says when an earlier model in the list gave no answer; "" when the first one answered."""
    before = models[:models.index(model)] if model in models else ()
    return f"Answered by {model}; no answer from {', '.join(before)}." if before else ""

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
# Tried in this order: the next one when a model is retired or out of capacity. Google retired some of these names in
# 2026 (ai.google.dev/gemini-api/docs/deprecations), so set the variable to a current model. The default changes only
# after newer models were measured on the same screenshots and prompts.
DEFAULT_GEMINI_MODELS: tuple[str, ...] = ("gemini-3-pro-preview", "gemini-3-flash-preview", "gemini-2.5-pro")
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

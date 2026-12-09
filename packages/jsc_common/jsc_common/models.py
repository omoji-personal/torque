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
# Checked on Google's models page (ai.google.dev/gemini-api/docs/models, which now opens
# aistudio.google.com/docs/models) on 2026-12-09:
# each is listed with image input. Strongest first; the next one is tried when a model is
# out of capacity.
DEFAULT_GEMINI_MODELS: tuple[str, ...] = ("gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def gemini_models(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The models to try, in order: `TORQUE_GEMINI_MODELS` when it names any, else the default."""
    raw = (os.environ if env is None else env).get(GEMINI_MODELS_ENV, "")
    names = tuple(name.strip() for name in raw.split(","))
    chosen = tuple(name for name in names if _MODEL_ID.match(name))
    return chosen or DEFAULT_GEMINI_MODELS

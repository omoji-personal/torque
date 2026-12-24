"""Torque runs on Python 3.10. Newer regular expression syntax loads on a newer Python and fails there."""

import importlib
import pkgutil
import re

import pytest

import torque


def _patterns(value):
    if isinstance(value, re.Pattern):
        yield value
    elif isinstance(value, (tuple, list, set, frozenset)):
        for item in value:
            yield from _patterns(item)
    elif isinstance(value, dict):
        yield from _patterns(tuple(value.values()))


def _too_new(pattern):
    """Possessive repeats and atomic groups came with Python 3.11; 3.10 does not compile them at all."""
    parser = getattr(re, "_parser", None)
    tree = repr(parser.parse(pattern.pattern, pattern.flags)) if parser else ""
    return "POSSESSIVE_REPEAT" in tree or "ATOMIC_GROUP" in tree


def test_no_pattern_of_torque_needs_a_newer_python():
    found, seen = [], 0
    for module in pkgutil.walk_packages(torque.__path__, "torque."):
        if module.name.endswith("__main__"):
            continue
        for name, value in vars(importlib.import_module(module.name)).items():
            for pattern in _patterns(value):
                seen += 1
                if _too_new(pattern):
                    found.append(f"{module.name}.{name}")
    assert seen > 50
    assert found == []


@pytest.mark.skipif(not hasattr(re, "_parser"), reason="Python 3.10 refuses this syntax itself")
@pytest.mark.parametrize("text", [r"a*+b", r"a++b", r"(?>a)b", r"(x(?:a{1,2}+))"])
def test_the_check_sees_the_newer_syntax(text):
    assert _too_new(re.compile(text))
    assert not _too_new(re.compile(r"a*b[*+]+(?!a)"))

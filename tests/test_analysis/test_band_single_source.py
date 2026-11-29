"""Guard: the vol/skew bands have exactly one source (Mo2).

Changing a band in one place (the IPS ``market_environment`` policy) moves
every consumer, and no consumer module re-hardcodes a band literal. Since
2.0.0 (#527) the policy has no code defaults at all.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect

from deltadewa.ips_config import IpsMarketEnvironment

# Load the modules via importlib: ``deltadewa.analysis.decision_matrix`` is
# shadowed by the re-exported ``decision_matrix`` function in the package
# namespace, so attribute-style ``import ... as`` would bind the function.
decision_matrix = importlib.import_module(
    "deltadewa.analysis.decision_matrix",
)
health = importlib.import_module("deltadewa.analysis.health")
market_environment = importlib.import_module(
    "deltadewa.analysis.market_environment",
)
# ``deltadewa.widgets.health_dashboard`` was a fifth guarded module until
# Stage 4.3 deleted it. It was the Jupyter gauge wall — the surface that
# held the duplicated band literals this guard was written for — so its
# removal shrinks the guard's scope rather than weakening it.

# The old duplicate band pairs, in the forms they appeared as source literals.
# Pair forms (not bare values) so the crash-vol-shock docstring's lone ``0.15``
# example is not a false positive.
_BANNED_PAIRS = (
    "0.15, 0.35",
    "(0.15, 0.35)",
    "0.30, 0.70",
    "(0.30, 0.70)",
    "0.15-0.35",
)
_MODULES = (health, market_environment, decision_matrix)


def test_no_duplicate_band_pair_literal_survives() -> None:
    """No consumer module carries a duplicated vol/skew band literal."""
    for module in _MODULES:
        src = inspect.getsource(module)
        for pair in _BANNED_PAIRS:
            assert pair not in src, (
                f"band literal {pair!r} still present in {module.__name__}"
            )


def test_health_module_no_longer_defines_band_constants() -> None:
    """The old health.py band constants are gone (single source is the IPS)."""
    assert not hasattr(health, "VOL_REGIME_LOW")
    assert not hasattr(health, "VOL_REGIME_HIGH")


def test_classify_vix_regime_takes_the_band_from_the_caller() -> None:
    """classify_vix_regime has no band default: the caller passes the IPS's."""
    sig = inspect.signature(market_environment.classify_vix_regime)
    assert sig.parameters["low"].default is inspect.Parameter.empty
    assert sig.parameters["high"].default is inspect.Parameter.empty


def test_entry_timing_skew_bands_are_required() -> None:
    """entry_timing_tree takes its skew band from the caller, never a default.

    8c: the old default (the IPS *defaults*, as fractions) was a second
    source — no caller passed the operator's own band, so step 2 graded on
    30/70 while /design's skew row displayed the IPS band. Required now,
    like the vix_* thresholds.
    """
    sig = inspect.signature(decision_matrix.entry_timing_tree)
    assert sig.parameters["skew_low"].default is inspect.Parameter.empty
    assert sig.parameters["skew_high"].default is inspect.Parameter.empty


def test_ips_market_environment_has_no_defaults() -> None:
    """Every band is the operator's: a missing key fails to load (#527)."""
    assert all(
        field.default is dataclasses.MISSING
        for field in dataclasses.fields(IpsMarketEnvironment)
    )

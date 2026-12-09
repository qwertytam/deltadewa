"""The required policy sections, for tests that build an IPS by hand.

Since 2.0.0 (#527) ``market_environment``, ``sizing``, ``vega``,
``maturity_buckets`` and ``maturity_selection`` have no code defaults,
3.0.0 adds ``review``, ``breach_escalation`` and ``pricing_feed``, and
4.0.0 adds ``history`` (#445): an ``IpsConfig`` needs them all. These are
the values the sections defaulted to before, so a test written against
those numbers keeps them. Vary one with ``dataclasses.replace``. A test
that reads a file uses ``config/ips.example.yaml``, whose values are the
same except for its ``data_ttl_minutes``.
"""

from __future__ import annotations

from typing import Any

from deltadewa.analysis.hedge_triggers import HedgeTriggerThresholds
from deltadewa.ips_config import (
    IpsBreachEscalation,
    IpsHistory,
    IpsMarketEnvironment,
    IpsMaturityBuckets,
    IpsMaturitySelection,
    IpsPricingFeed,
    IpsReview,
    IpsSizing,
    IpsVega,
)

MARKET_ENVIRONMENT = IpsMarketEnvironment(
    vol_regime_low=0.15,
    vol_regime_high=0.35,
    skew_low_pctile=30.0,
    skew_high_pctile=70.0,
    term_contango_tolerance=0.5,
    data_ttl_minutes=15.0,
    vix_very_high=40.0,
    vix_caution=25.0,
    vix_low=15.0,
    index_spot_divergence_warn_pct=2.0,
    skew_lookback_days=1260,
    vix_label_low_pct=25.0,
    vix_label_high_pct=75.0,
)
SIZING = IpsSizing(portfolio_beta=1.0)
VEGA = IpsVega(sufficiency_min_pct=1.5, sufficiency_max_pct=4.0)
REVIEW = IpsReview(
    interval_days=91,
    grace_days=14,
    override_max_age_days=7,
    dividend_yield_max_age_days=105,
)
BREACH_ESCALATION = IpsBreachEscalation(
    decision_needed_after_weeks=3,
    rearm_worsening_pct_of_edge=25.0,
)
HISTORY = IpsHistory(mark_late_after_days=10)
PRICING_FEED = IpsPricingFeed(
    rate_series="DGS1",
    feed_down_after_sessions=3,
    max_spread_pct=25.0,
    override_warn_vol_points=2.0,
)
MATURITY_BUCKETS = IpsMaturityBuckets(edges_days=(30, 90, 180, 365, 730))
MATURITY_SELECTION = IpsMaturitySelection(
    entry_tenor_years=1.5,
    maintain_min_years=1.0,
    maintain_max_years=2.0,
)

#: The same sections as ``ips.yaml`` mappings, for a test that writes a file.
SECTIONS_YAML: dict[str, dict[str, Any]] = {
    "market_environment": {
        "vol_regime_low": 0.15,
        "vol_regime_high": 0.35,
        "skew_low_pctile": 30.0,
        "skew_high_pctile": 70.0,
        "term_contango_tolerance": 0.5,
        "data_ttl_minutes": 15.0,
        "vix_very_high": 40.0,
        "vix_caution": 25.0,
        "vix_low": 15.0,
        "index_spot_divergence_warn_pct": 2.0,
        "skew_lookback_days": 1260,
        "vix_label_low_pct": 25.0,
        "vix_label_high_pct": 75.0,
    },
    "sizing": {"portfolio_beta": 1.0},
    "vega": {"sufficiency_min_pct": 1.5, "sufficiency_max_pct": 4.0},
    "review": {
        "interval_days": 91,
        "grace_days": 14,
        "override_max_age_days": 7,
        "dividend_yield_max_age_days": 105,
    },
    "breach_escalation": {
        "decision_needed_after_weeks": 3,
        "rearm_worsening_pct_of_edge": 25.0,
    },
    "history": {"mark_late_after_days": 10},
    "pricing_feed": {
        "rate_series": "DGS1",
        "feed_down_after_sessions": 3,
        "max_spread_pct": 25.0,
        "override_warn_vol_points": 2.0,
    },
    "maturity_buckets": {"edges_days": [30, 90, 180, 365, 730]},
    "maturity_selection": {
        "entry_tenor_years": 1.5,
        "maintain_min_years": 1.0,
        "maintain_max_years": 2.0,
    },
}


def policy_sections(**overrides: object) -> dict[str, Any]:
    """Return the required sections as ``IpsConfig`` keyword arguments.

    Args:
        **overrides: A section to use in place of its default here, by its
            ``IpsConfig`` field name.

    """
    sections: dict[str, Any] = {
        "market_environment": MARKET_ENVIRONMENT,
        "sizing": SIZING,
        "vega": VEGA,
        "review": REVIEW,
        "breach_escalation": BREACH_ESCALATION,
        "history": HISTORY,
        "pricing_feed": PRICING_FEED,
        "maturity_buckets": MATURITY_BUCKETS,
        "maturity_selection": MATURITY_SELECTION,
    }
    unknown = set(overrides) - set(sections)
    if unknown:
        msg = f"not a policy section: {sorted(unknown)}"
        raise TypeError(msg)
    sections.update(overrides)
    return sections


def hedge_thresholds(**overrides: float) -> HedgeTriggerThresholds:
    """Every hedge-trigger threshold, stated, for a test that builds one.

    ``HedgeTriggerThresholds`` has no defaults (5.0.0, #587). These are the
    values it carried before, which are also the shipped example's. Vary one
    with a keyword.
    """
    values: dict[str, float] = {
        "target_delta_ratio_pct": 90.0,
        "delta_ratio_deviation_warn_pct": 5.0,
        "delta_ratio_deviation_action_pct": 10.0,
        "expiry_urgent_days": 7,
        "expiry_soon_days": 21,
        "gamma_drift_moderate_pct": 2.0,
        "gamma_drift_high_pct": 5.0,
        "rally_monitor_pct": 5.0,
        "rally_review_pct": 10.0,
        "rally_action_pct": 15.0,
        "rally_urgent_pct": 20.0,
    }
    return HedgeTriggerThresholds(**{**values, **overrides})  # type: ignore[arg-type]

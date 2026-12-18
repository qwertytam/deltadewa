"""Tests for deltadewa.ips_config."""

from copy import deepcopy
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml

from deltadewa.clock import DEFAULT_PROGRAM_TIMEZONE
from deltadewa.constants import ExerciseStyle
from deltadewa.ips_config import (
    REMOVED_KEYS,
    IpsConfigError,
    _loader_keys,
    count_example_value_lines,
    example_value_sentence,
    load_ips_config,
    main,
)
from tests.ips_sections import SECTIONS_YAML

EXAMPLE_IPS_YAML = Path(__file__).parent.parent / "config" / "ips.example.yaml"
# #245: the real config/ips.yaml is gitignored (it holds this program's real
# policy), so the tracked config/ips.example.yaml — a documented placeholder
# template, not real values — is what these "shipped file" tests exercise.

# The convexity keys with no code default (#474).
_CLIFF: dict[str, int] = {
    "cliff_threshold_days": 150,
    "cliff_review_days": 90,
    "cliff_urgent_days": 30,
}

# The keys that lost their code default in 5.0.0 (#587): the section holds
# them all, and a test drops one to see it named.
_CONVEXITY_KNOBS: dict[str, Any] = {
    "crash_vol_shock": 0.15,
    "skew_steepening": 0.0,
    "skew_reference_delta": 0.10,
    "crash_floor_reported": True,
    "efficiency_min_ratio": 3.0,
    "efficiency_max_ratio": 6.0,
}
_TRIGGER_KNOBS: dict[str, Any] = {
    "target_delta_ratio_pct": 90.0,
    "expiry_urgent_days": 7,
    "expiry_soon_days": 21,
    "gamma_drift_moderate_pct": 2.0,
    "gamma_drift_high_pct": 5.0,
}

_VALID_CONFIG: dict[str, Any] = {
    "program": {"name": "SPX tail hedge", "instrument": "SPX"},
    "pricing": {"exercise_style": "EUROPEAN"},
    "budget": {"annual_carry_pct": 2.0},
    "convexity": {
        **_CLIFF,
        **_CONVEXITY_KNOBS,
        "crash_scenario_pct": -25.0,
        "target_min_pct": 10.0,
        "target_max_pct": 20.0,
    },
    "drawdown": {"max_tolerance_pct": 20.0},
    "triggers": {
        **_TRIGGER_KNOBS,
        "delta_ratio_deviation_warn_pct": 5.0,
        "delta_ratio_deviation_action_pct": 10.0,
        "roll_at_months_remaining": 9.0,
        "rally_monitor_pct": 5.0,
        "rally_review_pct": 10.0,
        "rally_action_pct": 15.0,
        "rally_urgent_pct": 20.0,
        "roll_review_buffer": 1.5,
    },
    "monetization": {
        "schedule": [
            {"gain_pct": 100, "sell_pct": 25},
            {"gain_pct": 200, "sell_pct": 25},
        ],
    },
    # The six sections with no code defaults since 2.0.0 (#527).
    **deepcopy(SECTIONS_YAML),
}


def _write_yaml(
    tmp_path: Path,
    config: dict,
    filename: str = "ips.yaml",
) -> Path:
    path = tmp_path / filename
    path.write_text(yaml.safe_dump(config))
    return path


class TestLoadIpsConfig:
    """Tests for load_ips_config."""

    def test_timezone_defaults_to_the_us_equity_calendar(
        self,
        tmp_path: Path,
    ) -> None:
        """An IPS with no ``timezone`` gets the exchange's, not the server's.

        The default is deliberately not UTC: a program that never names a
        timezone is still hedging SPX on the US calendar (#182).
        """
        config = dict(_VALID_CONFIG)

        program = load_ips_config(_write_yaml(tmp_path, config)).program

        assert program.timezone == DEFAULT_PROGRAM_TIMEZONE

    def test_timezone_is_read_from_policy(self, tmp_path: Path) -> None:
        """A program on another exchange sets its own trading calendar."""
        config = dict(_VALID_CONFIG)
        config["program"] = {**config["program"], "timezone": "Europe/London"}

        program = load_ips_config(_write_yaml(tmp_path, config)).program

        assert program.timezone == ZoneInfo("Europe/London")

    def test_unknown_timezone_is_a_policy_error(self, tmp_path: Path) -> None:
        """A typo'd zone fails loudly rather than silently falling back.

        Silently defaulting would price the book on a calendar the policy
        did not ask for, which is the class of quiet wrongness #182 exists
        to remove.
        """
        config = dict(_VALID_CONFIG)
        config["program"] = {**config["program"], "timezone": "Mars/Olympus"}

        with pytest.raises(IpsConfigError, match=r"program\.timezone"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_accepts_a_plain_string_path(self) -> None:
        """A ``str`` path loads, like the serializer's loaders (#182).

        Was: ``AttributeError: 'str' object has no attribute 'exists'`` —
        found while writing verification scripts for the review that filed
        the issue, which is exactly the "obvious" way to call it.
        """
        from_str = load_ips_config(str(EXAMPLE_IPS_YAML))
        from_path = load_ips_config(EXAMPLE_IPS_YAML)

        assert from_str == from_path

    def test_string_path_to_a_missing_file_raises_ips_config_error(
        self,
        tmp_path: Path,
    ) -> None:
        """The missing-file guard still fires, and still names the file.

        Accepting ``str`` must not turn a clear policy error into an
        ``AttributeError`` from somewhere deeper in the loader.
        """
        missing = str(tmp_path / "nope.yaml")

        with pytest.raises(IpsConfigError, match=r"ips\.yaml not found"):
            load_ips_config(missing)

    def test_loads_example_ips_yaml(self) -> None:
        """Test that the tracked config/ips.example.yaml loads (#245)."""
        ips = load_ips_config(EXAMPLE_IPS_YAML)

        assert ips.program.instrument == "SPX"
        assert ips.pricing.exercise_style == ExerciseStyle.EUROPEAN
        # Handbook family-office carry ceiling is 1% (Mi6); example default.
        assert ips.budget.annual_carry_pct == pytest.approx(1.0, rel=1e-7)
        assert ips.convexity.target_min_pct == pytest.approx(10.0, rel=1e-4)
        assert ips.convexity.target_max_pct == pytest.approx(20.0, rel=1e-4)
        assert ips.convexity.crash_vol_shock == pytest.approx(0.15, rel=1e-4)
        # #245's example uses its own placeholder, distinct from the 0.0
        # dataclass default, to show the field is meant to be set.
        assert ips.convexity.skew_steepening == pytest.approx(0.08, rel=1e-8)
        # M1.7: the steepening is anchored to each leg's ~10-delta wing.
        assert ips.convexity.skew_reference_delta == pytest.approx(
            0.10, rel=1e-8
        )
        assert ips.convexity.crash_floor_reported is True
        # M2.7: the example band is the handbook's own reading of the
        # convexity/carry ratio (< 3 poor, 3-6 acceptable, > 6 attractive).
        assert ips.convexity.efficiency_min_ratio == pytest.approx(3.0)
        assert ips.convexity.efficiency_max_ratio == pytest.approx(6.0)
        assert ips.drawdown.max_tolerance_pct == pytest.approx(15.0, rel=1e-4)
        assert ips.triggers.target_delta_ratio_pct == pytest.approx(
            90.0, rel=1e-4
        )
        assert ips.triggers.delta_ratio_deviation_warn_pct == pytest.approx(
            4.0, rel=1e-7
        )
        assert len(ips.monetization.schedule) == 3
        assert ips.monetization.schedule[0].gain_pct == 100

    def test_missing_file_raises(self, tmp_path: Path) -> None:
        """Test that a missing file raises IpsConfigError."""
        with pytest.raises(IpsConfigError, match="not found"):
            load_ips_config(tmp_path / "does_not_exist.yaml")

    def test_malformed_yaml_raises(self, tmp_path: Path) -> None:
        """Test that malformed YAML raises IpsConfigError."""
        path = tmp_path / "bad.yaml"
        path.write_text("program: [unterminated")

        with pytest.raises(IpsConfigError, match="Invalid YAML"):
            load_ips_config(path)

    def test_missing_section_raises(self, tmp_path: Path) -> None:
        """Test that a missing top-level section raises IpsConfigError."""
        config = {k: v for k, v in _VALID_CONFIG.items() if k != "budget"}
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="'budget'"):
            load_ips_config(path)

    def test_invalid_exercise_style_raises(self, tmp_path: Path) -> None:
        """Test that an unrecognized exercise_style raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "pricing": {"exercise_style": "BERMUDAN"},
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="exercise_style"):
            load_ips_config(path)

    def test_delta_drift_ordering_validated(self, tmp_path: Path) -> None:
        """Test that warn_pct >= action_pct raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "delta_ratio_deviation_warn_pct": 10.0,
                "delta_ratio_deviation_action_pct": 5.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(
            IpsConfigError, match="delta_ratio_deviation_warn_pct"
        ):
            load_ips_config(path)

    def test_convexity_min_max_ordering_validated(self, tmp_path: Path) -> None:
        """Test that target_min_pct > target_max_pct raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 30.0,
                "target_max_pct": 25.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="target_min_pct"):
            load_ips_config(path)

    def test_crash_scenario_pct_must_be_negative(self, tmp_path: Path) -> None:
        """Test that a non-negative crash_scenario_pct raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": 25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="crash_scenario_pct"):
            load_ips_config(path)

    def test_crash_knobs_round_trip_when_set(self, tmp_path: Path) -> None:
        """Explicit crash_vol_shock / crash_floor_reported are honoured."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "crash_vol_shock": 0.20,
                "skew_steepening": 0.30,
                "skew_reference_delta": 0.15,
                "crash_floor_reported": False,
            },
        }
        path = _write_yaml(tmp_path, config)

        ips = load_ips_config(path)

        assert ips.convexity.crash_vol_shock == pytest.approx(0.20, rel=1e-8)
        assert ips.convexity.skew_steepening == pytest.approx(0.30, rel=1e-8)
        assert ips.convexity.skew_reference_delta == pytest.approx(
            0.15, rel=1e-4
        )
        assert ips.convexity.crash_floor_reported is False

    def test_negative_crash_vol_shock_raises(self, tmp_path: Path) -> None:
        """A negative crash_vol_shock raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "crash_vol_shock": -0.05,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="crash_vol_shock"):
            load_ips_config(path)

    def test_negative_skew_steepening_raises(self, tmp_path: Path) -> None:
        """A negative skew_steepening raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "skew_steepening": -0.05,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="skew_steepening"):
            load_ips_config(path)

    @pytest.mark.parametrize("bad_delta", [0.0, -0.05, 0.5, 0.75])
    def test_skew_reference_delta_out_of_range_raises(
        self,
        tmp_path: Path,
        bad_delta: float,
    ) -> None:
        """A skew_reference_delta outside (0, 0.5) raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "skew_reference_delta": bad_delta,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="skew_reference_delta"):
            load_ips_config(path)

    def test_a_zero_efficiency_ceiling_raises(self, tmp_path: Path) -> None:
        """A band whose top is zero grades nothing, so it is refused."""
        config = deepcopy(_VALID_CONFIG)
        config["convexity"]["efficiency_min_ratio"] = 0.0
        config["convexity"]["efficiency_max_ratio"] = 0.0

        with pytest.raises(IpsConfigError, match="efficiency_max_ratio"):
            load_ips_config(_write_yaml(tmp_path, config))

    @pytest.mark.parametrize("value", ["false", 0, 1, None])
    def test_the_crash_floor_switch_must_be_a_real_boolean(
        self,
        tmp_path: Path,
        value: object,
    ) -> None:
        """A quoted "false" used to read as True; it is now refused."""
        config = deepcopy(_VALID_CONFIG)
        config["convexity"]["crash_floor_reported"] = value

        with pytest.raises(IpsConfigError, match="crash_floor_reported"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_efficiency_band_round_trips_when_set(
        self,
        tmp_path: Path,
    ) -> None:
        """A program running a different efficiency mandate is honoured."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "efficiency_min_ratio": 4.0,
                "efficiency_max_ratio": 9.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        ips = load_ips_config(path)

        assert ips.convexity.efficiency_min_ratio == pytest.approx(4.0)
        assert ips.convexity.efficiency_max_ratio == pytest.approx(9.0)

    def test_inverted_efficiency_band_raises(self, tmp_path: Path) -> None:
        """min > max would make ACCEPTABLE unreachable, so it's rejected."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "efficiency_min_ratio": 6.0,
                "efficiency_max_ratio": 3.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="efficiency_min_ratio"):
            load_ips_config(path)

    def test_negative_efficiency_min_raises(self, tmp_path: Path) -> None:
        """A negative efficiency floor raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "efficiency_min_ratio": -1.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="efficiency_min_ratio"):
            load_ips_config(path)

    @pytest.mark.parametrize(
        ("section", "key"),
        [
            ("convexity", "cliff_threshold_days"),
            ("convexity", "cliff_review_days"),
            ("convexity", "cliff_urgent_days"),
            ("triggers", "roll_review_buffer"),
            # 5.0.0 (#587): these had a default in code until then.
            *[("convexity", key) for key in _CONVEXITY_KNOBS],
            *[("triggers", key) for key in _TRIGGER_KNOBS],
        ],
    )
    def test_a_policy_key_with_no_default_is_required(
        self,
        tmp_path: Path,
        section: str,
        key: str,
    ) -> None:
        """#474: no code default stands in for a value the file omits."""
        config = deepcopy(_VALID_CONFIG)
        del config[section][key]

        with pytest.raises(IpsConfigError, match=f"'{key}'"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_cliff_thresholds_round_trip_when_set(
        self,
        tmp_path: Path,
    ) -> None:
        """A program wanting more warning before a roll is honoured."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "cliff_threshold_days": 270,
                "cliff_review_days": 120,
                "cliff_urgent_days": 45,
            },
        }
        path = _write_yaml(tmp_path, config)

        ips = load_ips_config(path)

        assert ips.convexity.cliff_threshold_days == 270
        assert ips.convexity.cliff_review_days == 120
        assert ips.convexity.cliff_urgent_days == 45

    def test_urgent_line_past_review_line_raises(self, tmp_path: Path) -> None:
        """URGENT must be reached after REVIEW, not before it.

        Inverted, every reading inside the review window would grade URGENT
        and the review line would be unreachable.
        """
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "cliff_review_days": 30,
                "cliff_urgent_days": 90,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="cliff_urgent_days"):
            load_ips_config(path)

    def test_negative_cliff_threshold_raises(self, tmp_path: Path) -> None:
        """A negative region boundary is meaningless, so it's rejected."""
        config = {
            **_VALID_CONFIG,
            "convexity": {
                **_CLIFF,
                **_CONVEXITY_KNOBS,
                "crash_scenario_pct": -25.0,
                "target_min_pct": 10.0,
                "target_max_pct": 20.0,
                "cliff_threshold_days": -10,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="cliff_threshold_days"):
            load_ips_config(path)

    def test_negative_budget_raises(self, tmp_path: Path) -> None:
        """Test that a negative annual_carry_pct raises IpsConfigError."""
        config = {**_VALID_CONFIG, "budget": {"annual_carry_pct": -1.0}}
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="annual_carry_pct"):
            load_ips_config(path)

    def test_monetization_schedule_over_100_percent_raises(
        self,
        tmp_path: Path,
    ) -> None:
        """Test that a schedule selling more than 100% raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "monetization": {
                "schedule": [
                    {"gain_pct": 100, "sell_pct": 60},
                    {"gain_pct": 200, "sell_pct": 60},
                ],
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="sell_pct"):
            load_ips_config(path)

    def test_review_buffer_round_trips_when_set(self, tmp_path: Path) -> None:
        """Test that an explicit roll_review_buffer is loaded as given."""
        config = {
            **_VALID_CONFIG,
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "roll_review_buffer": 2.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        ips = load_ips_config(path)

        assert ips.triggers.roll_review_buffer == pytest.approx(2.0, rel=1e-7)

    def test_roll_review_buffer_must_exceed_one(self, tmp_path: Path) -> None:
        """Test that roll_review_buffer <= 1.0 raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "roll_review_buffer": 1.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="roll_review_buffer"):
            load_ips_config(path)

    def test_target_delta_ratio_round_trip_when_set(
        self,
        tmp_path: Path,
    ) -> None:
        """An explicit target_delta_ratio_pct is loaded as given."""
        config = {
            **_VALID_CONFIG,
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "target_delta_ratio_pct": 80.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        ips = load_ips_config(path)

        assert ips.triggers.target_delta_ratio_pct == pytest.approx(
            80.0, rel=1e-4
        )

    def test_negative_target_delta_ratio_raises(
        self,
        tmp_path: Path,
    ) -> None:
        """A negative target_delta_ratio_pct raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "target_delta_ratio_pct": -10.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="target_delta_ratio_pct"):
            load_ips_config(path)


class TestMarketEnvironment:
    """Tests for the ``market_environment`` policy section (Mo2)."""

    def test_example_ips_yaml_market_environment(self) -> None:
        """The tracked config/ips.example.yaml carries the policy bands."""
        env = load_ips_config(EXAMPLE_IPS_YAML).market_environment

        assert env.vol_regime_low == pytest.approx(0.15, rel=1e-4)
        assert env.vol_regime_high == pytest.approx(0.35, rel=1e-4)
        assert env.skew_low_pctile == 30
        assert env.skew_high_pctile == 70
        assert env.term_contango_tolerance == pytest.approx(0.5, rel=1e-4)
        assert env.data_ttl_minutes == pytest.approx(1440.0, rel=1e-7)
        assert env.vix_very_high == pytest.approx(40.0)
        assert env.vix_caution == pytest.approx(25.0)
        assert env.vix_low == pytest.approx(15.0)
        assert env.index_spot_divergence_warn_pct == pytest.approx(2.0)
        # The handbook's trailing five years (#317): the window every
        # reported skew percentile is ranked over, pinned here.
        assert env.skew_lookback_days == 1260

    def test_round_trips_custom_values(self, tmp_path: Path) -> None:
        """Section values round-trip through the loader unchanged."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "vol_regime_low": 0.12,
                "vol_regime_high": 0.40,
                "skew_low_pctile": 20,
                "skew_high_pctile": 80,
                "term_contango_tolerance": 1.0,
                "data_ttl_minutes": 45,
                "vix_very_high": 35.0,
                "vix_caution": 22.0,
                "vix_low": 13.0,
                "index_spot_divergence_warn_pct": 3.5,
                "skew_lookback_days": 504,
            },
        }
        env = load_ips_config(_write_yaml(tmp_path, config)).market_environment

        assert env.vol_regime_low == pytest.approx(0.12, rel=1e-4)
        assert env.vol_regime_high == pytest.approx(0.40, rel=1e-8)
        assert env.skew_low_pctile == 20
        assert env.skew_high_pctile == 80
        assert env.term_contango_tolerance == pytest.approx(1.0, rel=1e-7)
        assert env.data_ttl_minutes == pytest.approx(45.0, rel=1e-7)
        assert env.vix_very_high == pytest.approx(35.0)
        assert env.vix_caution == pytest.approx(22.0)
        assert env.vix_low == pytest.approx(13.0)
        assert env.index_spot_divergence_warn_pct == pytest.approx(3.5)
        assert env.skew_lookback_days == 504

    def test_vol_low_not_below_high_raises(self, tmp_path: Path) -> None:
        """vol_regime_low >= vol_regime_high raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "vol_regime_low": 0.40,
                "vol_regime_high": 0.35,
            },
        }
        with pytest.raises(IpsConfigError, match="vol_regime_low"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_skew_low_not_below_high_raises(self, tmp_path: Path) -> None:
        """skew_low_pctile >= skew_high_pctile raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "skew_low_pctile": 75,
                "skew_high_pctile": 25,
            },
        }
        with pytest.raises(IpsConfigError, match="skew"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_skew_out_of_percentile_range_raises(
        self,
        tmp_path: Path,
    ) -> None:
        """A skew percentile above 100 raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "skew_low_pctile": 25,
                "skew_high_pctile": 120,
            },
        }
        with pytest.raises(IpsConfigError, match="skew"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_negative_term_tolerance_raises(self, tmp_path: Path) -> None:
        """A negative term_contango_tolerance raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "term_contango_tolerance": -0.5,
            },
        }
        with pytest.raises(IpsConfigError, match="term_contango_tolerance"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_zero_data_ttl_raises(self, tmp_path: Path) -> None:
        """A zero TTL would mark every cache hit STALE — refuse it."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "data_ttl_minutes": 0,
            },
        }
        with pytest.raises(IpsConfigError, match="data_ttl_minutes"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_negative_data_ttl_raises(self, tmp_path: Path) -> None:
        """A negative freshness window is meaningless."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "data_ttl_minutes": -5,
            },
        }
        with pytest.raises(IpsConfigError, match="data_ttl_minutes"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_vix_thresholds_out_of_order_raises(self, tmp_path: Path) -> None:
        """vix_low < vix_caution < vix_very_high must hold strictly."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "vix_low": 25.0,
                "vix_caution": 15.0,
                "vix_very_high": 40.0,
            },
        }
        with pytest.raises(IpsConfigError, match="vix"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_vix_caution_equal_to_very_high_raises(
        self,
        tmp_path: Path,
    ) -> None:
        """Boundaries are strict, not inclusive."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "vix_low": 15.0,
                "vix_caution": 40.0,
                "vix_very_high": 40.0,
            },
        }
        with pytest.raises(IpsConfigError, match="vix"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_negative_index_spot_divergence_raises(
        self,
        tmp_path: Path,
    ) -> None:
        """A negative divergence threshold is meaningless — refuse it."""
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "index_spot_divergence_warn_pct": -1.0,
            },
        }
        with pytest.raises(
            IpsConfigError,
            match="index_spot_divergence_warn_pct",
        ):
            load_ips_config(_write_yaml(tmp_path, config))

    @pytest.mark.parametrize("window", [0, 1, -252, 252.5, "1260", True])
    def test_invalid_skew_lookback_days_raises(
        self,
        tmp_path: Path,
        window: object,
    ) -> None:
        """The skew window must be an integer session count >= 2 (#317).

        Fewer than two sessions ranks the reading only against itself; a
        float or string is not a session count; YAML ``true`` is an int
        subclass in Python and must not slip through as ``1``.
        """
        config = {
            **_VALID_CONFIG,
            "market_environment": {
                **SECTIONS_YAML["market_environment"],
                "skew_lookback_days": window,
            },
        }
        with pytest.raises(IpsConfigError, match="skew_lookback_days"):
            load_ips_config(_write_yaml(tmp_path, config))


class TestExpiryTriggers:
    """Tests for the expiry trigger thresholds (Mo3)."""

    def test_example_ips_yaml_expiry(self) -> None:
        """The tracked config/ips.example.yaml carries the trigger keys."""
        triggers = load_ips_config(EXAMPLE_IPS_YAML).triggers

        assert triggers.expiry_urgent_days == 7
        assert triggers.expiry_soon_days == 21

    def test_round_trips_custom_values(self, tmp_path: Path) -> None:
        """Custom expiry values round-trip."""
        config = {
            **_VALID_CONFIG,
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "expiry_urgent_days": 10,
                "expiry_soon_days": 40,
            },
        }
        triggers = load_ips_config(_write_yaml(tmp_path, config)).triggers

        assert triggers.expiry_urgent_days == 10
        assert triggers.expiry_soon_days == 40

    def test_urgent_not_below_soon_raises(self, tmp_path: Path) -> None:
        """expiry_urgent_days >= expiry_soon_days raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "expiry_urgent_days": 30,
                "expiry_soon_days": 21,
            },
        }
        with pytest.raises(IpsConfigError, match="expiry_urgent_days"):
            load_ips_config(_write_yaml(tmp_path, config))


class TestGammaDriftBands:
    """Tests for the gamma-drift trigger bands (Mo3)."""

    def test_round_trips_custom_values(self, tmp_path: Path) -> None:
        """Custom gamma-drift bands round-trip."""
        config = {
            **_VALID_CONFIG,
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "gamma_drift_moderate_pct": 1.5,
                "gamma_drift_high_pct": 4.0,
            },
        }
        triggers = load_ips_config(_write_yaml(tmp_path, config)).triggers

        assert triggers.gamma_drift_moderate_pct == pytest.approx(1.5, rel=1e-7)
        assert triggers.gamma_drift_high_pct == pytest.approx(4.0, rel=1e-7)

    def test_moderate_not_below_high_raises(self, tmp_path: Path) -> None:
        """gamma_drift_moderate_pct >= gamma_drift_high_pct raises."""
        config = {
            **_VALID_CONFIG,
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "gamma_drift_moderate_pct": 5.0,
                "gamma_drift_high_pct": 2.0,
            },
        }
        with pytest.raises(IpsConfigError, match="gamma_drift_moderate_pct"):
            load_ips_config(_write_yaml(tmp_path, config))


class TestVegaSufficiency:
    """The vega band is policy (Part X #4), and the section is optional."""

    def test_example_ips_yaml_carries_the_band(self) -> None:
        ips = load_ips_config(EXAMPLE_IPS_YAML)

        assert ips.vega.sufficiency_min_pct == pytest.approx(1.5)
        assert ips.vega.sufficiency_max_pct == pytest.approx(4.0)

    def test_missing_section_falls_back_to_defaults(
        self,
        tmp_path: Path,
    ) -> None:
        """An ips.yaml written before this section existed still loads."""
        # _VALID_CONFIG has no vega section at all.
        path = _write_yaml(tmp_path, _VALID_CONFIG)

        ips = load_ips_config(path)

        assert ips.vega.sufficiency_min_pct == pytest.approx(1.5)
        assert ips.vega.sufficiency_max_pct == pytest.approx(4.0)

    def test_band_is_on_the_scale_the_metric_actually_produces(self) -> None:
        """The band must be reachable by a real book (#241).

        M2.7 seeded this band from ``dashboard.yaml``'s ``vega_sufficiency``
        gauge, whose numbers were a signed display axis rather than a band.
        The result (20-50) could not be hit: the metric divides by total
        portfolio value including the equity leg, so a tail-hedge book reads
        low single digits and ``/design`` said "outside band" always.

        This pins the *scale*, not the values — retune the band freely, but a
        band the canonical book cannot sit inside is the bug, not a policy.
        """
        ips = load_ips_config(EXAMPLE_IPS_YAML)
        canonical_book_reading_pct = 2.70  # spx_tail_20m, priced at 20% vol

        assert (
            ips.vega.sufficiency_min_pct
            <= canonical_book_reading_pct
            <= ips.vega.sufficiency_max_pct
        )

    def test_explicit_band_round_trips(self, tmp_path: Path) -> None:
        config = {
            **_VALID_CONFIG,
            "vega": {
                **SECTIONS_YAML["vega"],
                "sufficiency_min_pct": 12.5,
                "sufficiency_max_pct": 40.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        ips = load_ips_config(path)

        assert ips.vega.sufficiency_min_pct == pytest.approx(12.5)
        assert ips.vega.sufficiency_max_pct == pytest.approx(40.0)

    @pytest.mark.parametrize(
        ("min_pct", "max_pct"),
        [(50.0, 20.0), (20.0, 20.0)],
    )
    def test_non_increasing_band_raises(
        self,
        tmp_path: Path,
        min_pct: float,
        max_pct: float,
    ) -> None:
        """band_bar requires low < high, so a degenerate band is rejected."""
        config = {
            **_VALID_CONFIG,
            "vega": {
                **SECTIONS_YAML["vega"],
                "sufficiency_min_pct": min_pct,
                "sufficiency_max_pct": max_pct,
            },
        }
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="sufficiency_min_pct"):
            load_ips_config(path)

    def test_non_mapping_section_raises(self, tmp_path: Path) -> None:
        config = {**_VALID_CONFIG, "vega": 20.0}
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="vega"):
            load_ips_config(path)


class TestSizing:
    """Tests for the ``sizing`` policy section.

    Handbook `Beta-Adjusted Hedge Sizing
    <https://qwertytam.github.io/deltadewa-handbook/part-7/beta-adjusted-hedge-sizing/>`_.
    """

    def test_defaults_when_section_absent(self, tmp_path: Path) -> None:
        """A config without a sizing section defaults portfolio_beta to 1.0."""
        path = _write_yaml(tmp_path, _VALID_CONFIG)  # no sizing section
        assert load_ips_config(path).sizing.portfolio_beta == pytest.approx(
            1.0, rel=1e-4
        )

    def test_example_ips_yaml_sizing(self) -> None:
        """The tracked config/ips.example.yaml carries portfolio_beta 1.0."""
        assert load_ips_config(
            EXAMPLE_IPS_YAML
        ).sizing.portfolio_beta == pytest.approx(1.0, rel=1e-7)

    def test_round_trips_custom_value(self, tmp_path: Path) -> None:
        """A supplied portfolio_beta round-trips through the loader."""
        config = {
            **_VALID_CONFIG,
            "sizing": {**SECTIONS_YAML["sizing"], "portfolio_beta": 0.85},
        }
        sizing = load_ips_config(_write_yaml(tmp_path, config)).sizing
        assert sizing.portfolio_beta == pytest.approx(0.85, rel=1e-4)

    def test_zero_beta_raises(self, tmp_path: Path) -> None:
        """A non-positive portfolio_beta raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "sizing": {**SECTIONS_YAML["sizing"], "portfolio_beta": 0.0},
        }
        with pytest.raises(IpsConfigError, match="portfolio_beta"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_negative_beta_raises(self, tmp_path: Path) -> None:
        """A negative portfolio_beta raises IpsConfigError."""
        config = {
            **_VALID_CONFIG,
            "sizing": {**SECTIONS_YAML["sizing"], "portfolio_beta": -1.0},
        }
        with pytest.raises(IpsConfigError, match="portfolio_beta"):
            load_ips_config(_write_yaml(tmp_path, config))


class TestMaturitySelection:
    """#316: which tenors the program buys and holds -- no more hardcoded
    0.5y ladder/sizing default with nothing in the IPS behind it.
    """

    def test_defaults_when_section_absent(self, tmp_path: Path) -> None:
        """A config without the section falls back to the handbook
        18-month buy / 12-24 month maintain guidance.
        """
        path = _write_yaml(tmp_path, _VALID_CONFIG)
        selection = load_ips_config(path).maturity_selection

        assert selection.entry_tenor_years == pytest.approx(1.5)
        assert selection.maintain_min_years == pytest.approx(1.0)
        assert selection.maintain_max_years == pytest.approx(2.0)

    def test_example_ips_yaml_maturity_selection(self) -> None:
        """The tracked config/ips.example.yaml carries the section
        explicitly, matching the code default.
        """
        selection = load_ips_config(EXAMPLE_IPS_YAML).maturity_selection

        assert selection.entry_tenor_years == pytest.approx(1.5)
        assert selection.maintain_min_years == pytest.approx(1.0)
        assert selection.maintain_max_years == pytest.approx(2.0)

    def test_round_trips_custom_values(self, tmp_path: Path) -> None:
        """A supplied section round-trips through the loader."""
        config = {
            **_VALID_CONFIG,
            "maturity_selection": {
                **SECTIONS_YAML["maturity_selection"],
                "entry_tenor_years": 1.0,
                "maintain_min_years": 0.5,
                "maintain_max_years": 1.5,
            },
        }
        selection = load_ips_config(
            _write_yaml(tmp_path, config),
        ).maturity_selection

        assert selection.entry_tenor_years == pytest.approx(1.0)
        assert selection.maintain_min_years == pytest.approx(0.5)
        assert selection.maintain_max_years == pytest.approx(1.5)

    def test_entry_tenor_below_maintain_min_raises(
        self,
        tmp_path: Path,
    ) -> None:
        """A tenor policy that cannot describe a maturity range raises."""
        config = {
            **_VALID_CONFIG,
            "maturity_selection": {
                **SECTIONS_YAML["maturity_selection"],
                "entry_tenor_years": 0.5,
                "maintain_min_years": 1.0,
                "maintain_max_years": 2.0,
            },
        }
        with pytest.raises(IpsConfigError, match="maturity_selection"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_entry_tenor_above_maintain_max_raises(
        self,
        tmp_path: Path,
    ) -> None:
        """The entry tenor must not sit outside the maintain range."""
        config = {
            **_VALID_CONFIG,
            "maturity_selection": {
                **SECTIONS_YAML["maturity_selection"],
                "entry_tenor_years": 3.0,
                "maintain_min_years": 1.0,
                "maintain_max_years": 2.0,
            },
        }
        with pytest.raises(IpsConfigError, match="maturity_selection"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_non_positive_maintain_min_raises(self, tmp_path: Path) -> None:
        """A zero or negative floor cannot describe a maturity range."""
        config = {
            **_VALID_CONFIG,
            "maturity_selection": {
                **SECTIONS_YAML["maturity_selection"],
                "entry_tenor_years": 1.5,
                "maintain_min_years": 0.0,
                "maintain_max_years": 2.0,
            },
        }
        with pytest.raises(IpsConfigError, match="maturity_selection"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_ladder_maturities_years_is_derived_not_a_fourth_literal(
        self,
        tmp_path: Path,
    ) -> None:
        """The ladder's default rungs are the three fields, in order --
        so a fourth hardcoded literal cannot drift from them.
        """
        config = {
            **_VALID_CONFIG,
            "maturity_selection": {
                **SECTIONS_YAML["maturity_selection"],
                "entry_tenor_years": 1.25,
                "maintain_min_years": 0.75,
                "maintain_max_years": 1.75,
            },
        }
        selection = load_ips_config(
            _write_yaml(tmp_path, config),
        ).maturity_selection

        assert selection.ladder_maturities_years == (0.75, 1.25, 1.75)


class TestReview:
    """The required ``review`` section: the one typed input's cadence."""

    def test_both_shipped_templates_carry_it(self) -> None:
        for path in (EXAMPLE_IPS_YAML, _DEFAULT_IPS_YAML):
            assert load_ips_config(path).review.dividend_yield_max_age_days > 0

    def test_round_trips_a_custom_value(self, tmp_path: Path) -> None:
        config = {
            **_VALID_CONFIG,
            "review": {
                **SECTIONS_YAML["review"],
                "dividend_yield_max_age_days": 180,
            },
        }

        review = load_ips_config(_write_yaml(tmp_path, config)).review

        assert review.dividend_yield_max_age_days == 180

    @pytest.mark.parametrize("value", [0, -1, 1.5, True, "90"])
    def test_an_unreadable_cadence_is_refused(
        self,
        tmp_path: Path,
        value: object,
    ) -> None:
        config = {
            **_VALID_CONFIG,
            "review": {
                **SECTIONS_YAML["review"],
                "dividend_yield_max_age_days": value,
            },
        }

        with pytest.raises(IpsConfigError, match="dividend_yield_max_age"):
            load_ips_config(_write_yaml(tmp_path, config))

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("interval_days", 0),
            ("grace_days", -1),
            ("override_max_age_days", 0),
        ],
    )
    def test_an_unreadable_review_window_is_refused(
        self,
        tmp_path: Path,
        key: str,
        value: int,
    ) -> None:
        config = deepcopy(_VALID_CONFIG)
        config["review"][key] = value

        with pytest.raises(IpsConfigError, match=f"review.{key}"):
            load_ips_config(_write_yaml(tmp_path, config))

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("decision_needed_after_weeks", 0),
            ("decision_needed_after_weeks", True),
            ("rearm_worsening_pct_of_edge", 0),
            ("rearm_worsening_pct_of_edge", "25"),
        ],
    )
    def test_an_unreadable_escalation_policy_is_refused(
        self,
        tmp_path: Path,
        key: str,
        value: object,
    ) -> None:
        config = deepcopy(_VALID_CONFIG)
        config["breach_escalation"][key] = value

        with pytest.raises(IpsConfigError, match=f"breach_escalation.{key}"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_check_names_every_key_with_no_default_at_once(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        config = deepcopy(_VALID_CONFIG)
        del config["breach_escalation"]
        del config["triggers"]["roll_review_buffer"]
        del config["review"]["grace_days"]

        assert main(["--check", str(_write_yaml(tmp_path, config))]) == 1

        said = capsys.readouterr().err
        assert "NO code defaults that this file lacks" in said
        for key in (
            "breach_escalation.decision_needed_after_weeks",
            "review.grace_days",
            "triggers.roll_review_buffer",
        ):
            assert key in said

    def test_check_names_the_keys_that_lost_their_default_at_once(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A 4.x file that leaned on the defaults is told every key (#587)."""
        config = deepcopy(_VALID_CONFIG)
        for key in _CONVEXITY_KNOBS:
            del config["convexity"][key]
        for key in _TRIGGER_KNOBS:
            del config["triggers"][key]

        assert main(["--check", str(_write_yaml(tmp_path, config))]) == 1

        said = capsys.readouterr().err
        for key in _CONVEXITY_KNOBS:
            assert f"convexity.{key}" in said
        for key in _TRIGGER_KNOBS:
            assert f"triggers.{key}" in said


#: One value per removed key, as a 2.x file would carry it.
_REMOVED_SAMPLES: dict[str, object] = {
    "pricing_inputs": {"spot_max_age_days": 1},
    "pricing_feed.adopt": [],
    "pricing_feed.chain_source": "marketdata",
    "pricing_feed.max_quote_age_sessions": 3,
    "liquidity.observation_max_age_days": 30,
    "market_environment.spot_divergence_warn_pct": 2.0,
    "triggers.theta_cost_excellent_pct": 1.0,
    "triggers.theta_cost_acceptable_pct": 1.5,
}


class TestRemovedKeysAreRefused:
    """A removed key fails the load by name, never reading as policy."""

    def test_every_removed_key_has_a_sample(self) -> None:
        assert set(_REMOVED_SAMPLES) == set(REMOVED_KEYS)

    @pytest.mark.parametrize("key", sorted(_REMOVED_SAMPLES))
    def test_it_is_named_with_the_way_out(
        self,
        tmp_path: Path,
        key: str,
    ) -> None:
        config = deepcopy(_VALID_CONFIG)
        section, _, field = key.partition(".")
        if not field:
            config[section] = _REMOVED_SAMPLES[key]
        else:
            config.setdefault(section, {"spread_warn_pct": 10.0})
            config[section][field] = _REMOVED_SAMPLES[key]

        with pytest.raises(IpsConfigError) as raised:
            load_ips_config(_write_yaml(tmp_path, config))

        assert key in str(raised.value)
        assert "RUNBOOK" in str(raised.value)


#: The sections with no code defaults: absent, the file does not load.
_REQUIRED = (
    "market_environment",
    "sizing",
    "vega",
    "review",
    "breach_escalation",
    "pricing_feed",
    "maturity_buckets",
    "maturity_selection",
    "history",
)


class TestRequiredPolicySections:
    """The sections with no code defaults are required, every key.

    A file missing one fails to load and names what is missing, rather than
    grading the book on numbers the operator never wrote.
    """

    @pytest.mark.parametrize("section", _REQUIRED)
    def test_a_missing_section_does_not_load(
        self,
        tmp_path: Path,
        section: str,
    ) -> None:
        config = deepcopy(_VALID_CONFIG)
        del config[section]

        with pytest.raises(IpsConfigError, match=f"'{section}' section"):
            load_ips_config(_write_yaml(tmp_path, config))

    @pytest.mark.parametrize(
        ("section", "key"),
        [
            (section, key)
            for section in _REQUIRED
            for key in SECTIONS_YAML[section]
        ],
    )
    def test_a_missing_key_does_not_load(
        self,
        tmp_path: Path,
        section: str,
        key: str,
    ) -> None:
        config = deepcopy(_VALID_CONFIG)
        del config[section][key]

        with pytest.raises(IpsConfigError, match=f"'{key}'"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_every_missing_key_is_named_at_once(self, tmp_path: Path) -> None:
        config = deepcopy(_VALID_CONFIG)
        config["vega"] = {}

        with pytest.raises(
            IpsConfigError,
            match="'sufficiency_min_pct', 'sufficiency_max_pct'",
        ):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_the_example_sets_every_required_key(self) -> None:
        raw = yaml.safe_load(EXAMPLE_IPS_YAML.read_text(encoding="utf-8"))

        for section in _REQUIRED:
            assert set(raw[section]) == set(SECTIONS_YAML[section])

    @pytest.mark.parametrize("days", [0, -3, 10.5, "10", True, None])
    def test_a_bad_mark_late_window_does_not_load(
        self,
        tmp_path: Path,
        days: object,
    ) -> None:
        """The late-mark window is an integer day count >= 1 (9d.3)."""
        config = deepcopy(_VALID_CONFIG)
        config["history"]["mark_late_after_days"] = days

        with pytest.raises(IpsConfigError, match="integer >= 1"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_the_mark_late_window_is_read(self, tmp_path: Path) -> None:
        config = deepcopy(_VALID_CONFIG)
        config["history"]["mark_late_after_days"] = 9

        loaded = load_ips_config(_write_yaml(tmp_path, config))

        assert loaded.history.mark_late_after_days == 9


class TestRallyBands:
    """#297: the four handbook Rule 2 bands, required with no default."""

    def test_all_four_are_required(self, tmp_path: Path) -> None:
        for missing in (
            "rally_monitor_pct",
            "rally_review_pct",
            "rally_action_pct",
            "rally_urgent_pct",
        ):
            config = deepcopy(_VALID_CONFIG)
            del config["triggers"][missing]
            target = tmp_path / missing
            target.mkdir()
            path = _write_yaml(target, config)

            with pytest.raises(IpsConfigError, match=missing):
                load_ips_config(path)

    def test_a_non_increasing_ladder_is_rejected(self, tmp_path: Path) -> None:
        """A band above its successor would be unreachable in evaluation."""
        config = deepcopy(_VALID_CONFIG)
        config["triggers"]["rally_action_pct"] = 25.0
        path = _write_yaml(tmp_path, config)

        with pytest.raises(IpsConfigError, match="must be <"):
            load_ips_config(path)

    def test_the_retired_scalar_is_gone(self, tmp_path: Path) -> None:
        """rally_rebalance_pct is superseded, not aliased (#297)."""
        config = deepcopy(_VALID_CONFIG)
        path = _write_yaml(tmp_path, config)

        triggers = load_ips_config(path).triggers

        assert not hasattr(triggers, "rally_rebalance_pct")

    def test_the_shipped_example_states_the_handbook_bands(self) -> None:
        """5/10/15/20 — the numbers #245's sanitization had erased."""
        triggers = load_ips_config(EXAMPLE_IPS_YAML).triggers

        assert triggers.rally_monitor_pct == pytest.approx(5.0)
        assert triggers.rally_review_pct == pytest.approx(10.0)
        assert triggers.rally_action_pct == pytest.approx(15.0)
        assert triggers.rally_urgent_pct == pytest.approx(20.0)


class TestStrikeDriftRetirement:
    """#384: the strike-drift trigger is retired, not aliased."""

    def test_the_retired_fields_are_gone(self, tmp_path: Path) -> None:
        """strike_drift_max_otm_pct/_review_fraction are superseded by rally."""
        config = deepcopy(_VALID_CONFIG)
        path = _write_yaml(tmp_path, config)

        triggers = load_ips_config(path).triggers

        assert not hasattr(triggers, "strike_drift_max_otm_pct")
        assert not hasattr(triggers, "strike_drift_review_fraction")

    def test_a_shipped_file_carrying_the_old_keys_still_loads(
        self,
        tmp_path: Path,
    ) -> None:
        """The retired keys are ignored, not rejected as unknown."""
        config = {
            **deepcopy(_VALID_CONFIG),
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "strike_drift_max_otm_pct": 40.0,
                "strike_drift_review_fraction": 0.75,
            },
        }
        path = _write_yaml(tmp_path, config)

        triggers = load_ips_config(path).triggers

        assert not hasattr(triggers, "strike_drift_max_otm_pct")


class TestCheckCli:
    """#301: ``python -m deltadewa.ips_config --check`` — a restore-drill
    and deploy-pre-flight tool distinguishing the three outcomes a
    version-skewed ips.yaml can hit: won't load at all, loads silently
    defaulted, or loads silently carrying a retired key. See
    ``docs/RUNBOOK.md`` §7's drill and §4's pre-flight.
    """

    def test_check_flag_is_required(self) -> None:
        with pytest.raises(SystemExit) as exc_info:
            main([])
        assert exc_info.value.code == 2  # argparse's own usage-error code

    def test_a_valid_file_exits_zero(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, deepcopy(_VALID_CONFIG))

        exit_code = main(["--check", str(path)])

        assert exit_code == 0

    def test_a_file_that_wont_load_exits_one_and_names_the_field(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The class-A failure — e.g. a pre-#297 file missing a required
        rally band. load_ips_config's own message already names the
        exact field; --check must pass it through, not swallow it.
        """
        config = deepcopy(_VALID_CONFIG)
        del config["triggers"]["rally_monitor_pct"]
        path = _write_yaml(tmp_path, config)

        exit_code = main(["--check", str(path)])

        captured = capsys.readouterr()
        assert exit_code == 1
        assert "rally_monitor_pct" in captured.err

    def test_a_missing_required_section_fails_the_check(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """#527: a section that once had code defaults is now a load error."""
        config = deepcopy(_VALID_CONFIG)
        del config["maturity_buckets"]
        path = _write_yaml(tmp_path, config)

        exit_code = main(["--check", str(path)])

        assert exit_code == 1
        assert "maturity_buckets" in capsys.readouterr().err

    def test_absent_liquidity_is_reported_as_ungraded_not_defaulted(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """8c: `liquidity` has no code defaults, so "these have code
        defaults" would be false about it — it gets its own line saying
        the feature runs ungraded.
        """
        config = deepcopy(_VALID_CONFIG)
        assert "liquidity" not in config
        path = _write_yaml(tmp_path, config)

        exit_code = main(["--check", str(path)])

        out = capsys.readouterr().out
        defaults_line = next(
            line for line in out.splitlines() if "have code defaults" in line
        )
        assert exit_code == 0
        assert "liquidity" not in defaults_line
        assert "NO code defaults" in out
        assert "ungraded" in out

    def test_a_retired_key_warns_but_exits_zero_without_strict(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The class-C failure — #384's strike_drift_max_otm_pct still
        present in the file, loading fine, doing nothing.
        """
        config = {
            **deepcopy(_VALID_CONFIG),
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "strike_drift_max_otm_pct": 40.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        exit_code = main(["--check", str(path)])

        captured = capsys.readouterr()
        assert exit_code == 0
        assert "triggers.strike_drift_max_otm_pct" in captured.out
        assert "not applied" in captured.out

    def test_a_retired_key_fails_under_strict(self, tmp_path: Path) -> None:
        config = {
            **deepcopy(_VALID_CONFIG),
            "triggers": {
                **_VALID_CONFIG["triggers"],
                "strike_drift_max_otm_pct": 40.0,
            },
        }
        path = _write_yaml(tmp_path, config)

        exit_code = main(["--check", "--strict", str(path)])

        assert exit_code == 2

    def test_a_key_the_loader_reads_is_not_called_ignored(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """#543: ``liquidity.open_interest_min`` is a comment in the example.

        The loader reads it and applies it, so ``--check --strict`` must
        pass a file that sets it, with no warning.
        """
        config = {
            **deepcopy(_VALID_CONFIG),
            "liquidity": {"spread_warn_pct": 10.0, "open_interest_min": 100},
        }
        path = _write_yaml(tmp_path, config)

        exit_code = main(["--check", "--strict", str(path)])

        assert exit_code == 0
        assert "warnings:" not in capsys.readouterr().out
        assert load_ips_config(path).liquidity is not None
        assert load_ips_config(path).liquidity.open_interest_min == 100  # type: ignore[union-attr]

    def test_a_key_nothing_reads_still_warns(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """#543: recognising what the loader reads does not silence the rest."""
        config = {
            **deepcopy(_VALID_CONFIG),
            "liquidity": {
                "spread_warn_pct": 10.0,
                "open_interest_maximum": 100,
            },
        }
        path = _write_yaml(tmp_path, config)

        exit_code = main(["--check", "--strict", str(path)])

        assert exit_code == 2
        assert "liquidity.open_interest_maximum" in capsys.readouterr().out

    def test_every_key_the_example_carries_is_one_the_loader_reads(
        self,
    ) -> None:
        """The loader's own key list covers the example, so the two agree.

        Without this the list could drift behind the file it stands beside.
        A section the example carries as a list (``strike_ladder.rungs``)
        is a leaf, as ``--check`` treats it.
        """
        example = yaml.safe_load(EXAMPLE_IPS_YAML.read_text(encoding="utf-8"))

        known = _loader_keys()
        unread = [
            f"{section}.{key}"
            for section, body in example.items()
            if isinstance(body, dict)
            for key in body
            if f"{section}.{key}" not in known
        ]

        assert not unread
        assert set(example) <= known

    def test_the_shipped_example_has_no_warnings_under_strict(self) -> None:
        """The template every operator's real file starts from must
        itself carry no defaulted section and no unrecognised key —
        otherwise this check would cry wolf on a fresh copy.
        """
        exit_code = main(["--check", "--strict", str(EXAMPLE_IPS_YAML)])

        assert exit_code == 0

    def test_a_clean_file_reports_no_warnings_line(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        exit_code = main(["--check", "--strict", str(EXAMPLE_IPS_YAML)])

        captured = capsys.readouterr()
        assert exit_code == 0
        assert "warnings:" not in captured.out


class TestExampleValueMarkers:
    """#459: a policy copied from the template says so, and says how much."""

    def test_a_trailing_marker_counts_and_a_comment_line_does_not(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "ips.yaml"
        path.write_text(
            "# EXAMPLE VALUE - what the marker means\n"
            "budget:\n"
            "  # EXAMPLE VALUE sits at that edge\n"
            "  annual_carry_pct: 1.0  # EXAMPLE VALUE\n"
            "  band: 2.0  # EXAMPLE VALUE - said again\n"
            "  floor: 3.0  # a number of my own\n",
            encoding="utf-8",
        )

        assert count_example_value_lines(path) == 2

    def test_the_shipped_template_carries_them(self) -> None:
        template = Path("config/ips.example.yaml")

        assert count_example_value_lines(template) > 0

    def test_a_file_with_every_marker_deleted_counts_none(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "ips.yaml"
        template = Path("config/ips.example.yaml").read_text(encoding="utf-8")
        path.write_text(
            template.replace("# EXAMPLE VALUE", "#"),
            encoding="utf-8",
        )

        assert count_example_value_lines(path) == 0

    def test_a_file_that_cannot_be_read_counts_none(
        self,
        tmp_path: Path,
    ) -> None:
        assert count_example_value_lines(tmp_path / "absent.yaml") == 0

    def test_the_sentence_names_the_marker_the_count_and_the_remedy(
        self,
    ) -> None:
        said = example_value_sentence(31)

        assert "still carries EXAMPLE VALUE placeholders" in said
        assert "31 lines" in said
        assert "delete its marker" in said

    def test_check_says_so_and_still_exits_zero(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = tmp_path / "ips.yaml"
        path.write_text(
            Path("config/ips.example.yaml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )

        exit_code = main(["--check", str(path)])

        assert exit_code == 0
        assert "still carries EXAMPLE VALUE" in capsys.readouterr().out

    def test_check_is_quiet_about_a_file_with_no_markers(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = _write_yaml(tmp_path, deepcopy(_VALID_CONFIG))

        main(["--check", str(path)])

        assert "EXAMPLE VALUE" not in capsys.readouterr().out


class TestLiquidity:
    """The optional ``liquidity`` policy section (8c, N10).

    No code defaults: the handbook gives no number for either warning
    sign, so an absent section means "ungraded", and a present one must
    say both grading keys.
    """

    def test_absent_section_is_none_not_defaults(self, tmp_path: Path) -> None:
        ips = load_ips_config(_write_yaml(tmp_path, _VALID_CONFIG))

        assert ips.liquidity is None
        # "Running on code defaults" would be false — there are none.

    def test_example_template_carries_the_section(self) -> None:
        liquidity = load_ips_config(EXAMPLE_IPS_YAML).liquidity

        assert liquidity is not None
        assert liquidity.spread_warn_pct == pytest.approx(10.0)
        assert liquidity.open_interest_min is None

    def test_round_trips_custom_values(self, tmp_path: Path) -> None:
        config = {
            **_VALID_CONFIG,
            "liquidity": {"spread_warn_pct": 7.5, "open_interest_min": 250},
        }
        liquidity = load_ips_config(_write_yaml(tmp_path, config)).liquidity

        assert liquidity is not None
        assert liquidity.spread_warn_pct == pytest.approx(7.5)
        assert liquidity.open_interest_min == 250

    @pytest.mark.parametrize(
        ("section", "match"),
        [
            ({"open_interest_min": 1}, "spread_warn_pct"),
            ({"spread_warn_pct": 0}, "spread_warn_pct"),
            (
                {"spread_warn_pct": 10.0, "open_interest_min": -1},
                "open_interest_min",
            ),
            (
                {"spread_warn_pct": 10.0, "open_interest_min": True},
                "open_interest_min",
            ),
        ],
    )
    def test_invalid_section_raises(
        self,
        tmp_path: Path,
        section: dict[str, object],
        match: str,
    ) -> None:
        config = {**_VALID_CONFIG, "liquidity": section}

        with pytest.raises(IpsConfigError, match=match):
            load_ips_config(_write_yaml(tmp_path, config))


class TestPricingFeed:
    """The required ``pricing_feed`` section (9b, 9c.3).

    No code defaults: which Treasury series stands for the book rate, how
    old the prices may be before the feed is down, and how wide a quote or an
    override's gap may be are program decisions.
    """

    def test_both_shipped_templates_carry_it(self) -> None:
        for path in (EXAMPLE_IPS_YAML, _DEFAULT_IPS_YAML):
            feed = load_ips_config(path).pricing_feed

            assert feed.rate_series == "DGS1"
            assert feed.feed_down_after_sessions == 3
            assert feed.max_spread_pct == pytest.approx(25.0)
            assert feed.override_warn_vol_points == pytest.approx(2.0)

    def test_round_trips_custom_values(self, tmp_path: Path) -> None:
        section = {
            "rate_series": "DGS2",
            "feed_down_after_sessions": 2,
            "max_spread_pct": 15.5,
            "override_warn_vol_points": 1.25,
        }
        config = {**_VALID_CONFIG, "pricing_feed": section}

        feed = load_ips_config(_write_yaml(tmp_path, config)).pricing_feed

        assert feed.rate_series == "DGS2"
        assert feed.feed_down_after_sessions == 2
        assert feed.max_spread_pct == pytest.approx(15.5)
        assert feed.override_warn_vol_points == pytest.approx(1.25)

    @pytest.mark.parametrize(
        ("overrides", "match"),
        [
            ({"rate_series": "DGS2MO"}, "rate_series"),
            ({"rate_series": 1}, "rate_series"),
            ({"feed_down_after_sessions": 0}, "feed_down_after_sessions"),
            ({"feed_down_after_sessions": 2.5}, "feed_down_after_sessions"),
            ({"feed_down_after_sessions": True}, "feed_down_after_sessions"),
            ({"max_spread_pct": 0}, "max_spread_pct"),
            ({"max_spread_pct": -1.0}, "max_spread_pct"),
            ({"max_spread_pct": True}, "max_spread_pct"),
            ({"override_warn_vol_points": 0}, "override_warn_vol_points"),
        ],
    )
    def test_invalid_values_raise(
        self,
        tmp_path: Path,
        overrides: dict[str, object],
        match: str,
    ) -> None:
        config = {
            **_VALID_CONFIG,
            "pricing_feed": {**SECTIONS_YAML["pricing_feed"], **overrides},
        }

        with pytest.raises(IpsConfigError, match=match):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_section_must_be_a_mapping(self, tmp_path: Path) -> None:
        config = {**_VALID_CONFIG, "pricing_feed": ["spot"]}

        with pytest.raises(IpsConfigError, match="pricing_feed"):
            load_ips_config(_write_yaml(tmp_path, config))


_DEFAULT_IPS_YAML = (
    Path(__file__).parent.parent / "examples" / "ips" / "ips_default.yaml"
)


class TestStrikeLadder:
    """The optional ``strike_ladder`` policy section (8d, #410).

    No code defaults: the handbook calls 35/40/25 an example, so an absent
    section means "the composer seeds from the live book", and a present
    one must state rungs whose weights sum to 100.
    """

    def test_absent_section_is_none_not_defaults(self, tmp_path: Path) -> None:
        ips = load_ips_config(_write_yaml(tmp_path, _VALID_CONFIG))

        assert ips.strike_ladder is None

    @pytest.mark.parametrize(
        "template",
        [EXAMPLE_IPS_YAML, _DEFAULT_IPS_YAML],
        ids=["ips.example.yaml", "ips_default.yaml"],
    )
    def test_both_shipped_templates_carry_the_handbook_example(
        self,
        template: Path,
    ) -> None:
        ladder = load_ips_config(template).strike_ladder

        assert ladder is not None
        assert [(r.pct_otm, r.weight_pct) for r in ladder.rungs] == [
            (20.0, 35.0),
            (30.0, 40.0),
            (40.0, 25.0),
        ]
        assert all(r.maturity_years is None for r in ladder.rungs)

    def test_explicit_maturity_is_kept(self, tmp_path: Path) -> None:
        config = {
            **_VALID_CONFIG,
            "strike_ladder": {
                "rungs": [
                    {"pct_otm": 20, "weight_pct": 60, "maturity_years": 1.0},
                    {"pct_otm": 20, "weight_pct": 40, "maturity_years": 2.0},
                ],
            },
        }

        ladder = load_ips_config(_write_yaml(tmp_path, config)).strike_ladder

        assert ladder is not None
        assert [r.maturity_years for r in ladder.rungs] == [1.0, 2.0]

    @pytest.mark.parametrize(
        ("section", "match"),
        [
            ("not a mapping", "must be a mapping"),
            ({}, "rungs"),
            ({"rungs": []}, "non-empty"),
            ({"rungs": "20/30/40"}, "non-empty"),
            ({"rungs": ["20"]}, r"rungs\[0\] must be a mapping"),
            (
                {"rungs": [{"pct_otm": 20.0}]},
                "requires both 'pct_otm' and 'weight_pct'",
            ),
            (
                {"rungs": [{"pct_otm": 20.0, "weight_pct": 90.0}]},
                "sum to 100",
            ),
            (
                {
                    "rungs": [
                        {"pct_otm": 20.0, "weight_pct": 60.0},
                        {"pct_otm": 30.0, "weight_pct": 60.0},
                    ],
                },
                "sum to 100",
            ),
            (
                {"rungs": [{"pct_otm": 100.0, "weight_pct": 100.0}]},
                r"pct_otm must be in \[0, 100\)",
            ),
            (
                {"rungs": [{"pct_otm": -5.0, "weight_pct": 100.0}]},
                r"pct_otm must be in \[0, 100\)",
            ),
            (
                {"rungs": [{"pct_otm": 20.0, "weight_pct": 0.0}]},
                "weight_pct must be > 0",
            ),
            (
                {"rungs": [{"pct_otm": True, "weight_pct": 100.0}]},
                "pct_otm must be a number",
            ),
            (
                {
                    "rungs": [
                        {
                            "pct_otm": 20.0,
                            "weight_pct": 100.0,
                            "maturity_years": 0.0,
                        },
                    ],
                },
                "maturity_years must be > 0",
            ),
            (
                {
                    "rungs": [
                        {"pct_otm": 20.0, "weight_pct": 50.0},
                        {"pct_otm": 20.0, "weight_pct": 50.0},
                    ],
                },
                "repeats",
            ),
        ],
    )
    def test_invalid_section_raises(
        self,
        tmp_path: Path,
        section: object,
        match: str,
    ) -> None:
        config = {**_VALID_CONFIG, "strike_ladder": section}

        with pytest.raises(IpsConfigError, match=match):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_absent_ladder_is_reported_as_unseeded_not_defaulted(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """--check says this section has NO code defaults, not "defaulted"."""
        path = _write_yaml(tmp_path, deepcopy(_VALID_CONFIG))

        exit_code = main(["--check", str(path)])

        out = capsys.readouterr().out
        defaults_line = next(
            line for line in out.splitlines() if "have code defaults" in line
        )
        assert exit_code == 0
        assert "strike_ladder" not in defaults_line
        assert "NO code defaults" in out
        assert "strike_ladder" in out

    def test_a_ladder_in_the_file_silences_the_no_default_note(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        config = deepcopy(_VALID_CONFIG)
        config["strike_ladder"] = {
            "rungs": [{"pct_otm": 20.0, "weight_pct": 100.0}],
        }
        path = _write_yaml(tmp_path, config)

        exit_code = main(["--check", str(path)])

        out = capsys.readouterr().out
        assert exit_code == 0
        assert "is not a key this loader" not in out
        no_default_line = [
            line for line in out.splitlines() if "NO code defaults" in line
        ]
        assert not any("strike_ladder" in line for line in no_default_line)

    def test_omitted_tenor_collides_with_an_explicit_entry_tenor(
        self,
        tmp_path: Path,
    ) -> None:
        """{20} and {20, maturity_years: <entry tenor>} are one rung.

        The ladder object rejects them as a repeat, so a file that loaded
        here would later raise when the composer built it from the IPS.
        """
        config = {
            **_VALID_CONFIG,
            "maturity_selection": {
                **SECTIONS_YAML["maturity_selection"],
                "entry_tenor_years": 1.5,
                "maintain_min_years": 1.0,
                "maintain_max_years": 2.0,
            },
            "strike_ladder": {
                "rungs": [
                    {"pct_otm": 20.0, "weight_pct": 50.0},
                    {
                        "pct_otm": 20.0,
                        "weight_pct": 50.0,
                        "maturity_years": 1.5,
                    },
                ],
            },
        }

        with pytest.raises(IpsConfigError, match="repeats"):
            load_ips_config(_write_yaml(tmp_path, config))

    def test_a_different_explicit_tenor_is_not_a_repeat(
        self,
        tmp_path: Path,
    ) -> None:
        config = {
            **_VALID_CONFIG,
            "strike_ladder": {
                "rungs": [
                    {"pct_otm": 20.0, "weight_pct": 50.0},
                    {
                        "pct_otm": 20.0,
                        "weight_pct": 50.0,
                        "maturity_years": 2.0,
                    },
                ],
            },
        }

        ladder = load_ips_config(_write_yaml(tmp_path, config)).strike_ladder

        assert ladder is not None
        assert len(ladder.rungs) == 2

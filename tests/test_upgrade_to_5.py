"""upgrade_to_5: a 4.x ips.yaml becomes a 5.0.0 one, once (#587).

Every book here is invented. The fixture is the shipped example with the keys
5.0.0 requires taken out and the two retired keys put in, which is what a
4.x file that leaned on the code's defaults looks like.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from deltadewa.ips_config import IpsConfigError, load_ips_config
from deltadewa.upgrade_to_5 import (
    BACKUP_DIR_NAME,
    CannotConvertError,
    convert_text,
    main,
)

EXAMPLE = Path("config/ips.example.yaml")

#: The keys 5.0.0 requires that 4.x filled from the code, with the value 4.x
#: used. The converter must write exactly these.
_ADDED: dict[str, Any] = {
    "convexity": {
        "crash_vol_shock": 0.15,
        "skew_steepening": 0.0,
        "skew_reference_delta": 0.10,
        "crash_floor_reported": True,
        "efficiency_min_ratio": 3.0,
        "efficiency_max_ratio": 6.0,
    },
    "triggers": {
        "target_delta_ratio_pct": 90.0,
        "expiry_urgent_days": 7,
        "expiry_soon_days": 21,
        "gamma_drift_moderate_pct": 2.0,
        "gamma_drift_high_pct": 5.0,
    },
}
_RETIRED = ("theta_cost_excellent_pct", "theta_cost_acceptable_pct")


def _four_x(*, keep: tuple[str, ...] = ()) -> dict[str, Any]:
    """The example as a 4.x file that omitted the defaulted keys."""
    data = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    for section, keys in _ADDED.items():
        for key in keys:
            if f"{section}.{key}" not in keep:
                del data[section][key]
    data["triggers"]["theta_cost_excellent_pct"] = 1.0
    data["triggers"]["theta_cost_acceptable_pct"] = 1.5
    return data


def _write(tmp_path: Path, data: dict[str, Any] | str) -> Path:
    path = tmp_path / "ips.yaml"
    path.write_text(
        data if isinstance(data, str) else yaml.safe_dump(data),
        encoding="utf-8",
    )
    return path


class TestTheConversion:
    """Each key, then the whole."""

    @pytest.mark.parametrize(
        ("section", "key"),
        [(s, k) for s, keys in _ADDED.items() for k in keys],
    )
    def test_a_missing_key_is_written_with_the_value_4x_ran_on(
        self,
        section: str,
        key: str,
    ) -> None:
        keep = tuple(
            f"{s}.{k}"
            for s, keys in _ADDED.items()
            for k in keys
            if (s, k) != (section, key)
        )
        data = _four_x(keep=keep)

        converted = convert_text(yaml.safe_dump(data))

        assert converted.added == (f"{section}.{key}",)
        assert (
            yaml.safe_load(converted.text)[section][key]
            == (_ADDED[section][key])
        )

    @pytest.mark.parametrize("key", _RETIRED)
    def test_a_retired_key_is_removed(self, key: str) -> None:
        converted = convert_text(yaml.safe_dump(_four_x()))

        assert f"triggers.{key}" in converted.removed
        assert key not in yaml.safe_load(converted.text)["triggers"]

    def test_the_whole_file_loads_and_runs_on_the_same_policy(
        self,
        tmp_path: Path,
    ) -> None:
        """The 5.0.0 file reads what the 4.x file did: no number moves."""
        path = _write(tmp_path, convert_text(yaml.safe_dump(_four_x())).text)

        ips = load_ips_config(path)

        for key, value in _ADDED["convexity"].items():
            assert getattr(ips.convexity, key) == value
        for key, value in _ADDED["triggers"].items():
            assert getattr(ips.triggers, key) == value

    def test_a_value_the_file_already_states_is_not_touched(self) -> None:
        data = _four_x()
        data["convexity"]["crash_vol_shock"] = 0.22
        data["triggers"]["expiry_soon_days"] = 30

        converted = convert_text(yaml.safe_dump(data))
        out = yaml.safe_load(converted.text)

        assert out["convexity"]["crash_vol_shock"] == pytest.approx(0.22)
        assert out["triggers"]["expiry_soon_days"] == 30
        assert "convexity.crash_vol_shock" not in converted.added

    def test_a_second_run_changes_nothing(self) -> None:
        once = convert_text(yaml.safe_dump(_four_x()))

        twice = convert_text(once.text)

        assert twice.text == once.text
        assert twice.added == ()
        assert twice.removed == ()

    def test_comments_and_layout_survive(self) -> None:
        text = (
            "# my policy\n"
            "convexity:\n"
            "  # the crash depth\n"
            "  crash_scenario_pct: -25.0\n"
            "  # trailing note\n"
            "\n"
            "# the triggers\n"
            "triggers:\n"
            "  theta_cost_excellent_pct: 1.0  # keep an eye\n"
            "  roll_review_buffer: 1.5\n"
            "\n"
            "budget:\n"
            "  annual_carry_pct: 1.0\n"
        )

        converted = convert_text(text)

        lines = converted.text.split("\n")
        assert "# my policy" in lines
        assert "  # the crash depth" in lines
        assert "# the triggers" in lines
        assert not any("theta_cost_excellent_pct" in line for line in lines)
        added = [line for line in lines if "added by upgrade_to_5" in line]
        assert len(added) == len(converted.added)
        # A key goes inside its own section, indented as its neighbours are.
        convexity = lines.index("convexity:")
        triggers = lines.index("triggers:")
        assert all(
            convexity < lines.index(line) < triggers
            for line in added
            if line.lstrip().startswith(tuple(_ADDED["convexity"]))
        )
        assert all(line.startswith("  ") for line in added)

    def test_a_missing_section_cannot_be_converted(self) -> None:
        with pytest.raises(CannotConvertError):
            convert_text("budget:\n  annual_carry_pct: 1.0\n")


class TestTheRun:
    """The command: dry run, backup, write, verify."""

    def test_a_dry_run_writes_nothing_and_names_keys(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = _write(tmp_path, _four_x())
        before = path.read_text(encoding="utf-8")

        code = main(["--ips", str(path)])

        out = capsys.readouterr().out
        assert code == 0
        assert path.read_text(encoding="utf-8") == before
        assert not (tmp_path / BACKUP_DIR_NAME).exists()
        assert "keys to add: 11 key(s)" in out
        assert "keys to remove: 2 key(s)" in out
        assert "Dry run" in out

    def test_write_backs_up_converts_and_loads(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = _write(tmp_path, _four_x())
        original = path.read_text(encoding="utf-8")

        code = main(["--ips", str(path), "--write"])

        assert code == 0
        assert (tmp_path / BACKUP_DIR_NAME / "ips.yaml").read_text(
            encoding="utf-8",
        ) == original
        load_ips_config(path)
        assert "PROBLEM" not in capsys.readouterr().out

    def test_the_output_names_no_value(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        data = _four_x()
        data["budget"]["annual_carry_pct"] = 7.77
        path = _write(tmp_path, data)

        main(["--ips", str(path), "--write"])

        out = capsys.readouterr().out
        assert "7.77" not in out
        for keys in _ADDED.values():
            for value in keys.values():
                assert f": {value}" not in out

    def test_an_unwritable_folder_is_a_problem_line_not_a_traceback(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        path = _write(tmp_path, _four_x())
        before = path.read_text(encoding="utf-8")

        def refuse(*_args: object, **_kwargs: object) -> None:
            raise PermissionError

        monkeypatch.setattr("deltadewa.upgrade_to_5.shutil.copy2", refuse)

        code = main(["--ips", str(path), "--write"])

        out = capsys.readouterr().out
        assert code == 1
        assert "PROBLEM: ips.yaml: cannot write (PermissionError)" in out
        assert path.read_text(encoding="utf-8") == before

    def test_a_second_write_changes_nothing_and_keeps_the_first_backup(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = _write(tmp_path, _four_x())
        original = path.read_text(encoding="utf-8")
        main(["--ips", str(path), "--write"])
        converted = path.read_text(encoding="utf-8")

        code = main(["--ips", str(path), "--write"])

        assert code == 0
        assert path.read_text(encoding="utf-8") == converted
        assert (tmp_path / BACKUP_DIR_NAME / "ips.yaml").read_text(
            encoding="utf-8",
        ) == original
        assert "Nothing to convert" in capsys.readouterr().out

    def test_a_file_that_cannot_be_converted_is_not_written(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        data = deepcopy(_four_x())
        del data["convexity"]
        path = _write(tmp_path, data)
        before = path.read_text(encoding="utf-8")

        code = main(["--ips", str(path), "--write"])

        assert code == 1
        assert path.read_text(encoding="utf-8") == before
        assert "PROBLEM" in capsys.readouterr().out

    def test_a_converted_file_that_still_does_not_load_is_reported(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        data = _four_x()
        del data["budget"]
        path = _write(tmp_path, data)

        code = main(["--ips", str(path), "--write"])

        out = capsys.readouterr().out
        assert code == 1
        assert "does not load (IpsConfigError)" in out
        assert "--check" in out
        with pytest.raises(IpsConfigError):
            load_ips_config(path)

    def test_a_missing_file_is_a_problem_not_a_crash(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        code = main(["--ips", str(tmp_path / "absent.yaml")])

        assert code == 1
        assert "PROBLEM" in capsys.readouterr().out

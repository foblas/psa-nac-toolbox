"""Swipe volume: the Python side of the settings agrees with the C program,
the settings file round-trips, and the start-up script honours ENABLED."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from nac_manager import remote_files as rf
from nac_manager import topswipe as ts

ROOT = Path(__file__).resolve().parents[2]
GESTURE_C = (ROOT / "nac" / "apps" / "topswipe" / "src" / "gesture.c").read_text()
SH = shutil.which("sh")


def test_defaults_match_the_c_program():
    body = GESTURE_C.split("void ts_config_defaults", 1)[1].split("}", 1)[0]
    c_defaults = dict(re.findall(r"c->(\w+) = '?(\w+)'?;", body))
    s = ts.TopswipeSettings()
    assert {k.upper() for k in c_defaults} == set(ts.BY_KEY)
    for key, value in c_defaults.items():
        assert str(getattr(s, key.upper())) == value, key


def test_ranges_match_the_c_program():
    c_ranges = {k: (int(lo), int(hi)) for k, lo, hi in
                re.findall(r'\{"(\w+)", (\d+), (\w+(?: - 1)?), FIELD', GESTURE_C.replace("SCREEN_W - 1", "1919")
                           .replace("SCREEN_H - 1", "719").replace("SCREEN_W", "1920").replace("SCREEN_H", "720"))}
    assert c_ranges, "no ranges found in gesture.c"
    for key, (lo, hi) in c_ranges.items():
        s = ts.BY_KEY[key]
        assert (s.lo, s.hi) == (lo, hi), key
    assert set(c_ranges) | {"AXIS"} == set(ts.BY_KEY)


def test_settings_description_matches_the_program():
    # share/topswipe/settings, what the NAC settings page shows (NAC_SETTINGS_PLAN.md):
    # the same keys, defaults and ranges as the manager (and so as gesture.c)
    text = rf.read("/Data/mnt-wt/custom/share/topswipe/settings").decode("ascii")
    assert "\r" not in text
    head = dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))
    assert head == {"title": "Swipe volume", "file": "etc/topswipe.conf",
                    "apply": "restart start.d/70-topswipe.sh"}   # a SIGHUP can't start it
    assert ts.CONF.endswith("/" + head["file"])
    rows = {}
    for line in text.splitlines():
        if not line or line.startswith("#") or "=" in line:
            continue
        m = re.fullmatch(r'(\w+) +(bool|int|enum) +(\S+) +(\S+) +"([^"]+)"', line)
        assert m, line
        rows[m[1]] = m.groups()[1:]
    assert list(rows) and set(rows) == set(ts.BY_KEY)
    for key, (kind, spec, default, label) in rows.items():
        s = ts.BY_KEY[key]
        assert default == str(s.default), key
        if kind == "bool":
            assert spec == "-" and (s.lo, s.hi) == (0, 1), key
        elif kind == "int":
            assert spec == f"{s.lo}..{s.hi}", key
        else:
            assert tuple(spec.split("|")) == s.choices, key


def test_repo_default_file_is_the_rendered_defaults():
    assert rf.read(ts.CONF) == ts.render_conf(ts.TopswipeSettings())


def test_render_and_parse_round_trip():
    s = ts.TopswipeSettings(AXIS="y", ZONE_X0=0, ZONE_X1=320, ZONE_Y0=200, ZONE_Y1=620, STEP_PX=60, INVERT=1)
    assert ts.parse_conf(ts.render_conf(s).decode()) == s
    # like the program: invalid values, unknown and old keys leave the defaults
    p = ts.parse_conf("STEP_PX=0\nAXIS=z\nCOLOUR=1\nSINK=3\nFEEDBACK=0\nMETHOD=dbus\nMAX_STEPS = 5 # five\n")
    assert p == ts.TopswipeSettings(MAX_STEPS=5)


def test_validation():
    assert ts.TopswipeSettings().errors() == {}
    errs = ts.TopswipeSettings(ZONE_X0=500, ZONE_X1=400, STEP_PX=2, AXIS="z").errors()
    assert set(errs) == {"ZONE_X1", "STEP_PX", "AXIS"}


class _Runner:
    """Answers read_conf_command() like the NAC's shell would."""
    def __init__(self, conf: str | None):
        self.conf = conf

    def run(self, command, timeout=10.0):
        from nac_manager.models import CommandResult
        out = "TS_NO_CONF\n" if self.conf is None else "TS_CONF\n" + self.conf
        return CommandResult(command=command, stdout=out.replace("\n", "\r\n"), exit_code=0)


def test_settings_are_read_from_the_nac():
    from nac_manager.actions.topswipe import load_settings_values
    values, note = load_settings_values(_Runner("ZONE_Y1=485\nSINK=1\nAXIS=y\n"))
    assert values is not None and values["zone_y1"] == 485 and values["axis"] == "y"
    assert values["step_px"] == 80 and "sink" not in values and "from the NAC" in note
    values, note = load_settings_values(_Runner(None))
    assert values is None and "defaults" in note


@pytest.mark.skipif(not SH, reason="no POSIX sh")
@pytest.mark.parametrize("conf, expect", [
    ("ENABLED=0   # off\n", "disabled in"),
    ("ENABLED=1\n", "missing"),
    ("STEP_PX=90\n", "disabled in"),      # no ENABLED line: off by default
    ("ENABLED=0\nENABLED=1\n", "missing"),  # the last one wins
])
def test_start_script_honours_enabled(tmp_path, conf, expect):
    script = rf.read(ts.START).decode()
    (tmp_path / "topswipe.conf").write_text(conf)
    script = (script.replace("/Data/mnt-wt/custom/etc/topswipe.conf", (tmp_path / "topswipe.conf").as_posix())
              .replace("/Data/mnt-wt/custom/bin/nac-topswipe", (tmp_path / "nac-topswipe").as_posix())
              .replace("/tmp/nac-topswipe.pid", (tmp_path / "pid").as_posix()))
    out = subprocess.run([SH, "-c", script], capture_output=True, text=True).stdout
    assert expect in out


class _NoSsh:
    def upload(self, path, data):
        return False


def test_programs_only_go_over_ssh():
    class Runner:
        def run(self, *a, **k):
            raise AssertionError("must not fall back to the shell")
    with pytest.raises(rf.CopyError, match="only be copied over SSH"):
        rf.copy(Runner(), ts.BIN, b"\x7fELF\x00\x01", "755", uploader=_NoSsh(), binary=True)
    assert rf.is_binary(ts.BIN) and not rf.is_binary(ts.START)


def test_tasks_are_wired():
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.tasks import coerce_values, get_task

    install = get_task("topswipe_install")
    assert install.category == "Custom" and [s.action_id for s in install.steps] == ["topswipe_install"]
    settings = get_task("topswipe_settings")
    assert settings.load_values is not None
    values, errors = coerce_values(settings, {"step_px": "60", "axis": "y"})
    assert errors == {}
    plan = settings.plans(values, None)[0][1]  # type: ignore[arg-type]
    assert any("STEP_PX=60" in c for c in plan.nac_commands) and any("AXIS=y" in c for c in plan.nac_commands)
    assert not any("SINK" in c or "FEEDBACK" in c or "METHOD" in c for c in plan.nac_commands)
    assert get_task("topswipe_remove").steps[0].action_id == "topswipe_remove"


def test_programs_are_replaced_without_a_bak_copy():
    assert ".bak" in rf.finish_command(ts.CONF, b"x\n", "644")
    assert ".bak" not in rf.finish_command(ts.BIN, b"\x7fELF", "755", backup=False)

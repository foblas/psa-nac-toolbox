"""tools/make_release.py: which part changed, and the checks before a release."""

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("make_release", REPO / "tools" / "make_release.py")
mr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mr)


def test_what_changed():
    apps = mr.app_files()
    assert {"nac/prebuilt/nac-appserver", "nac/webapp/dist/nac-page.js", "nac/apps/aawifi/start.d/66-aawifi.sh"} <= apps
    assert "nac/prebuilt/nac-liveview" not in apps  # the manager's own tool
    for files, want in (([], (False, False)),
                        (["README.md", "nac/apps/aanav/src/aanav.c", "manager/tests/test_tasks.py"], (False, False)),
                        (["nac/prebuilt/nac-appserver"], (True, False)),
                        (["nac/apps/aanav/app.toml"], (True, False)),
                        (["manager/src/nac_manager/backup.py"], (False, True)),
                        (["nac/prebuilt/nac-liveview"], (False, True)),
                        (["nac/prebuilt/nac-aawifi", "nac/system/startup/x"], (True, True))):
        assert mr.what_changed(files, apps) == want, files


def test_notes_say_who_has_to_update():
    commits = ["Fix the lanes", "Rebuild NAC programs from abc"]
    text = mr.notes(22, 21, True, False, commits)
    assert text.startswith("**Manager: no changes.**") and "- Fix the lanes\n" in text and "Rebuild" not in text
    assert "compare/v21...v22" in text
    assert mr.notes(22, 21, False, True, []).startswith("**Apps: no changes.**")
    assert mr.notes(22, 21, True, True, []).startswith("**Update both**")
    first = mr.notes(21, None, True, True, [])
    assert "first release" in first and "Changes since" not in first
    # the links in it lead somewhere
    assert "### Which firmware they work on" in (REPO / "README.md").read_text(encoding="utf-8")


@pytest.fixture
def fake_git(monkeypatch):
    answers = {"status": "", "tag": "v20\nv21\nvideo\nv1.0", "rev-list": "old", "rev-parse": "head"}
    monkeypatch.setattr(mr, "git", lambda *args: answers[args[0]])
    monkeypatch.setattr(mr.build_nac, "source_hash",
                        lambda: mr.json.loads(mr.build_nac.MANIFEST.read_text(encoding="utf-8"))["source_sha256"])
    return answers


def test_checks(fake_git, monkeypatch):
    assert mr.check(22, False) == 21
    with pytest.raises(mr.ReleaseError, match="another commit"):
        mr.check(21, False)
    with pytest.raises(mr.ReleaseError, match="refuses older"):
        mr.check(19, False)
    fake_git["rev-list"] = "head"  # GitHub makes it from the pushed tag
    assert mr.check(21, False) == 20
    fake_git["tag"] = ""
    assert mr.check(21, False) is None
    fake_git["status"] = " M README.md"
    with pytest.raises(mr.ReleaseError, match="committed"):
        mr.check(22, False)
    assert mr.check(22, True) is None
    monkeypatch.setattr(mr.build_nac, "source_hash", lambda: "other")
    with pytest.raises(mr.ReleaseError, match="build_nac"):
        mr.check(22, True)

"""bundle.py: where the files for the user go, from a checkout, a wheel and the .exe."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

from nac_manager import backup, bundle
from nac_manager.actions import screenshot
from nac_manager.tui import package_picker

MANAGER = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_folders_of_a_checkout():
    assert backup.DEFAULT_BACKUP_DIR == MANAGER / "backups"
    assert screenshot.DEFAULT_SCREENSHOT_DIR == MANAGER / "screenshots"
    assert package_picker.PACKAGE_BUILD_DIR == MANAGER.parent / "dist"


def test_installed_it_is_the_folder_it_was_started_from(tmp_path, monkeypatch):
    catalog = tmp_path / "apps.json"
    catalog.write_text("{}")
    monkeypatch.setattr(bundle, "_catalog", catalog)
    monkeypatch.chdir(tmp_path)
    assert bundle.home() == bundle.home(up=1) == Path.cwd()


def test_the_exe_reads_the_payload_beside_it(tmp_path):
    """nac-manager.exe has none of the NAC's files in it (tools/build_exe.py)"""
    build_exe = _load("build_exe", MANAGER.parent / "tools" / "build_exe.py")
    count = build_exe.write_payload(tmp_path / "payload")
    files = [p for p in (tmp_path / "payload").rglob("*") if p.is_file()]
    assert len(files) == count + 1 and (tmp_path / "payload/apps.json") in files

    # Dropbear's license asks to be handed out with it
    assert "Matt Johnston" in build_exe.DROPBEAR_LICENSE.read_text(encoding="utf-8")

    code = ("import sys; sys.frozen = True; sys.executable = sys.argv[1]; from nac_manager import bundle; "
            "print(bundle.payload_root(), len(bundle.CATALOG), 'nac_payload' in sys.modules)")

    def run(folder: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-c", code, str(folder / "nac-manager.exe")], cwd=tmp_path,
                              env=os.environ | {"PYTHONPATH": str(MANAGER / "src")}, capture_output=True, text=True)

    assert run(tmp_path).stdout.split()[-2:] == [str(len(bundle.CATALOG)), "False"]
    assert "unpack the whole zip" in run(tmp_path / "elsewhere").stderr

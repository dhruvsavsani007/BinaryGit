"""Phase 10: packaging - installer script, icon, release workflow, PyPI metadata."""

import re
import tomllib
from pathlib import Path

import yaml

import binarygit

ROOT = Path(__file__).resolve().parents[1]


def test_package_version_is_in_sync():
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert meta["project"]["version"] == binarygit.__version__


def test_icon_has_the_sizes_windows_needs():
    from PIL import Image
    im = Image.open(ROOT / "packaging" / "binarygit.ico")
    assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= set(im.info["sizes"])


def test_installer_script_is_per_user_and_cleans_up():
    iss = (ROOT / "packaging" / "binarygit.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in iss                       # no administrator rights needed
    assert re.search(r"^AppId=\{\{[0-9A-F-]{36}\}", iss, re.M)        # fixed id: upgrades replace the old version
    assert 'binarygitw.exe"; Parameters: "gui"' in iss                # Start menu entry: windowless GUI, no console
    assert 'Parameters: "gui --quit"' in iss                      # uninstall stops a running copy first
    assert "RemoveFromPath" in iss and "CurUninstallStepChanged" in iss
    assert 'Parameters: "uninstall --global"' in iss                # Git setup undone on uninstall
    assert "SetupIconFile=binarygit.ico" in iss


def test_release_workflow_publishes_installer_and_gates_pypi():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    assert "-setup.exe" in jobs["publish"]["steps"][-1]["run"]
    assert "vars.PUBLISH_PYPI == 'true'" in jobs["pypi"]["if"]
    assert jobs["pypi"]["permissions"] == {"id-token": "write"}        # trusted publishing, no stored token
    steps = " ".join(str(s.get("run", "")) + str(s.get("name", "")) for s in jobs["windows"]["steps"])
    assert "signtool" in steps and "build_installer.py" in steps and "unins000.exe" in steps

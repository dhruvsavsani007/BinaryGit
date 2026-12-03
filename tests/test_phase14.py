"""Phase 14: merged-result preview for every format; windowless launcher."""

from __future__ import annotations

import json
import threading
import time

import pytest

from binarygit.core.errors import BinaryGitError
from binarygit.core.registry import find_plugin
from binarygit.services.sessions import SessionManager
from tests.test_phase11 import PARAS, odt
from tests.test_phase12 import BASE, ods


# ---------------------------------------------------------------- merged-result preview

def test_result_diff_against_each_side_for_documents():
    mgr = SessionManager()
    e = mgr.from_bytes(odt(PARAS), odt(["First X."] + PARAS[1:]), odt(PARAS[:2] + ["Third Y."]), "a.odt")
    ours = [c["description"] for c in mgr.result_diff(e.id, "ours")["changes"]]
    theirs = [c["description"] for c in mgr.result_diff(e.id, "theirs")["changes"]]
    assert any("Third Y." in d for d in ours) and not any("First X." in d for d in ours)
    assert any("First X." in d for d in theirs) and not any("Third Y." in d for d in theirs)
    base = mgr.result_diff(e.id, "base")
    assert base["against"] == "base" and base["unresolved"] == 0 and len(base["changes"]) == 4


def test_result_diff_shows_unresolved_conflicts_as_ours():
    mgr = SessionManager()
    e = mgr.from_bytes(b'{"a": 1, "b": 2}', b'{"a": 5, "b": 2}', b'{"a": 7, "b": 3}', "a.json")
    d = mgr.result_diff(e.id, "ours")
    assert d["unresolved"] == 1
    assert [c["ref"] for c in d["changes"]] == ["$.b"]                 # only theirs' clean change
    s = e.session
    mgr.resolve(e.id, s.conflicts[0].id, "theirs")
    d = mgr.result_diff(e.id, "ours")
    assert d["unresolved"] == 0 and sorted(c["ref"] for c in d["changes"]) == ["$.a", "$.b"]


def test_result_diff_for_grids_and_bad_side():
    mgr = SessionManager()
    e = mgr.from_bytes(ods({"Data": BASE}), ods({"Data": [["hdr"]] + BASE}),
                       ods({"Data": BASE[:2] + [[2, "PEAR", 20]] + BASE[3:]}), "a.ods")
    d = mgr.result_diff(e.id, "ours")
    assert d["view"]["kind"] == "grid" and [c["description"] for c in d["changes"]] == ["Data!B4 'pear' -> 'PEAR'"]
    with pytest.raises(BinaryGitError):
        mgr.result_diff(e.id, "nobody")


def test_merged_odf_compared_with_its_input_shows_no_style_noise():
    """Automatic styles renamed by content must rename to the same names again
    (a merged file read back keeps its names): no false formatting changes."""
    p = find_plugin("a.odt")
    s = p.merge(odt(PARAS), odt(["First X."] + PARAS[1:], bold_name="T4"), odt(PARAS, bold_name="T9"), "a.odt")
    out = s.build_output()
    fd = p.diff(odt(["First X."] + PARAS[1:], bold_name="T4"), out, "a.odt")
    assert fd.identical, [c.description for c in fd.changes]


# ---------------------------------------------------------------- launcher

def test_launcher_single_instance_and_quit(tmp_path, monkeypatch):
    from binarygit import launcher
    from binarygit.server import app as server_app
    monkeypatch.setenv("BINARYGIT_HOME", str(tmp_path))
    monkeypatch.setattr(server_app, "QUIT_HANDLERS", [])
    opened: list[str] = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda u: opened.append(u))
    assert launcher.running_url() is None
    # port 0 would pick 8765 when free; use any free port to keep tests independent
    monkeypatch.setattr(launcher, "DEFAULT_PORT", 0)
    th = threading.Thread(target=launcher.serve, args=(None, 0, False, False), daemon=True)
    th.start()
    for _ in range(100):
        if launcher.running_url():
            break
        time.sleep(0.1)
    url = launcher.running_url()
    assert url and json.loads((tmp_path / "server.json").read_text())["url"] == url
    # a second start only opens the browser on the running one
    assert launcher.main(["--repo", str(tmp_path)]) == 0
    assert opened and opened[0].startswith(url)
    assert launcher.main(["--quit"]) == 0
    th.join(10)
    assert not th.is_alive()
    assert not (tmp_path / "server.json").exists()
    assert launcher.main(["--quit"]) == 0                      # nothing running: still fine


def test_quit_endpoint_refused_without_launcher(monkeypatch):
    from fastapi.testclient import TestClient

    from binarygit.server import app as server_app
    monkeypatch.setattr(server_app, "QUIT_HANDLERS", [])
    c = TestClient(server_app.app)
    assert c.get("/api/ping").json()["app"] == "binarygit"
    r = c.post("/api/app/quit", headers={"x-binarygit": "1"}, json={})
    assert r.status_code == 400

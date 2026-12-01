import base64
import json

import pytest
from fastapi.testclient import TestClient

import factory
from binarygit.cli import main
from binarygit.server.app import app

H = {"X-BinaryGit": "1"}


def write(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def test_cli_merge_with_rules(tmp_path, capsys):
    b = write(tmp_path, "b.xlsx", factory.simple())
    o = write(tmp_path, "o.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 100)))
    t = write(tmp_path, "t.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 200)))
    out = str(tmp_path / "out.xlsx")
    assert main(["merge", b, o, t, "-o", out]) == 1                     # conflict, nothing written
    assert not (tmp_path / "out.xlsx").exists()
    rules = write(tmp_path, "rules.json", json.dumps({"Sheet1!A1": "theirs"}).encode())
    assert main(["merge", b, o, t, "-o", out, "--rules", rules, "--report", str(tmp_path / "r.json")]) == 0
    assert factory.load((tmp_path / "out.xlsx").read_bytes())["Sheet1"]["A1"].value == 200
    assert json.loads((tmp_path / "r.json").read_text())["conflict_count"] == 1
    # manual value through rules
    rules2 = write(tmp_path, "rules2.json", json.dumps({"*": "=B1+1"}).encode())
    assert main(["merge", b, o, t, "-o", out, "--rules", rules2]) == 0
    assert factory.load((tmp_path / "out.xlsx").read_bytes())["Sheet1"]["A1"].value == "=B1+1"
    # refuses to overwrite inputs
    assert main(["merge", b, o, t, "-o", o, "--take", "theirs"]) == 2


def test_cli_diff_formats(tmp_path, capsys):
    a = write(tmp_path, "a.xlsx", factory.build())
    b = write(tmp_path, "b.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B3", 1)))
    assert main(["diff", a, b]) == 0
    assert "Sales!B3" in capsys.readouterr().out
    assert main(["diff", a, b, "--exit-code"]) == 1
    for fmt in ("json", "html", "md", "csv"):
        out = tmp_path / f"r.{fmt}"
        assert main(["diff", a, b, "--format", fmt, "-o", str(out)]) == 0
        assert "B3" in out.read_text(encoding="utf-8-sig")


def test_cli_textconv(tmp_path, capsys):
    a = write(tmp_path, "a.xlsx", factory.build())
    assert main(["textconv", a]) == 0
    assert '[sheet "Sales"]' in capsys.readouterr().out
    bad = write(tmp_path, "bad.xlsx", b"junk")
    assert main(["textconv", bad]) == 0          # never breaks git diff
    assert "binarygit" in capsys.readouterr().out


def test_cli_resolve_in_repo(repo, capsys):
    repo.install_driver()
    repo.commit("attrs", ".gitattributes")
    repo.write("b.xlsx", factory.simple())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "f")
    repo.write("b.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 2)))
    repo.commit("t")
    repo.git("checkout", "-q", "main")
    repo.write("b.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 3)))
    repo.commit("o")
    repo.git("merge", "feature" if False else "f", "--no-edit", check=False)
    r = str(repo.path)
    assert main(["conflicts", "--repo", r, "-v"]) == 0
    assert "cell_value" in capsys.readouterr().out
    assert main(["resolve", "b.xlsx", "--repo", r, "--take", "theirs"]) == 1     # no --confirm
    assert main(["resolve", "b.xlsx", "--repo", r, "--take", "theirs", "--confirm", "--stage"]) == 0
    assert repo.git("diff", "--name-only", "--diff-filter=U").stdout.strip() == ""
    assert factory.load(repo.read("b.xlsx"))["Sheet1"]["A1"].value == 2


# --- REST API ------------------------------------------------------------------

@pytest.fixture
def client():
    return TestClient(app)


def test_api_requires_mutation_header_and_local_host(client, repo):
    assert client.post("/api/repo/open", json={"path": str(repo.path)}).status_code == 403
    assert client.get("/api/health", headers={"host": "evil.example.com"}).status_code == 403
    assert client.get("/api/health").status_code == 200


def test_api_full_conflict_flow(client, repo):
    repo.install_driver()
    repo.commit("attrs", ".gitattributes")
    repo.write("b.xlsx", factory.build())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "f")
    repo.write("b.xlsx", factory.build(lambda wb: (wb["Sales"].__setitem__("B3", 2), wb["Sales"].__setitem__("C3", 9))))
    repo.commit("t")
    repo.git("checkout", "-q", "main")
    repo.write("b.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B3", 3)))
    repo.commit("o")
    repo.git("merge", "f", "--no-edit", check=False)
    r = str(repo.path)
    s = client.post("/api/repo/open", json={"path": r}, headers=H).json()
    assert s["branch"] == "main" and s["conflicts"] == ["b.xlsx"]
    conf = client.get("/api/conflicts", params={"repo": r}).json()
    f = conf["files"][0]
    assert f["conflict_count"] == 1 and f["categories"] == {"cell_value": 1}
    sid = f["session_id"]
    sess = client.get(f"/api/merge/sessions/{sid}").json()
    cid = sess["conflicts"][0]["id"]
    sheet = client.get(f"/api/merge/sessions/{sid}/sheet", params={"name": "Sales", "side": "theirs", "around": "B3"}).json()
    assert sheet["cells"]["B3"]["v"] == 2
    assert client.post(f"/api/merge/sessions/{sid}/resolve", json={"conflict_id": cid, "choice": "nope"},
                       headers=H).status_code == 400
    sess = client.post(f"/api/merge/sessions/{sid}/resolve",
                       json={"conflict_id": cid, "choice": "manual", "manual": "=2+3"}, headers=H).json()
    assert sess["complete"]
    pv = client.post(f"/api/merge/sessions/{sid}/preview", headers=H).json()
    assert pv["ok"], pv
    assert client.post(f"/api/merge/sessions/{sid}/apply", json={"confirm": False}, headers=H).status_code == 409
    res = client.post(f"/api/merge/sessions/{sid}/apply", json={"confirm": True, "mark_resolved": True}, headers=H).json()
    assert res["applied"]["staged"]
    ws = factory.load(repo.read("b.xlsx"))["Sales"]
    assert ws["B3"].value == "=2+3" and ws["C3"].value == 9
    rep = client.get(f"/api/merge/sessions/{sid}/report", params={"format": "md"})
    assert rep.status_code == 200 and "cell_value" in rep.text


def test_api_diff_and_reports(client, repo):
    repo.write("b.xlsx", factory.build())
    repo.commit("c1")
    repo.write("b.xlsx", factory.build(lambda wb: wb["Sales"].insert_rows(3)))
    r = str(repo.path)
    d = client.get("/api/diff", params={"repo": r, "path": "b.xlsx"}).json()
    assert any(c["kind"] == "row_inserted" for c in d["changes"])
    assert d["view"]["sheets"][0]["rows"]
    rep = client.get("/api/diff/report", params={"repo": r, "path": "b.xlsx", "format": "csv"})
    assert rep.status_code == 200 and "row_inserted" in rep.text
    log = client.get("/api/repo/log", params={"repo": r, "path": "b.xlsx"}).json()
    assert log[0]["subject"] == "c1"


def test_api_upload_diff(client):
    a = base64.b64encode(factory.simple()).decode()
    b = base64.b64encode(factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 7))).decode()
    d = client.post("/api/diff/upload", json={"name": "x.xlsx", "old_b64": a, "new_b64": b}, headers=H).json()
    assert d["changes"][0]["ref"] == "A1"


def test_api_websocket_job(client, repo):
    repo.write("b.xlsx", factory.build())
    repo.commit("c1")
    repo.write("b.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B3", 1)))
    with client.websocket_connect("/ws/jobs") as ws:
        ws.send_json({"id": "j1", "action": "diff", "params": {"repo": str(repo.path), "path": "b.xlsx"}})
        msgs = []
        while True:
            m = ws.receive_json()
            msgs.append(m)
            if m["type"] in ("result", "error"):
                break
    assert msgs[-1]["type"] == "result"
    assert any(m["type"] == "progress" for m in msgs)
    assert msgs[-1]["data"]["summary"]["total"] >= 1


def test_api_settings_roundtrip(client):
    s = client.put("/api/settings", json={"ignore_formatting": True, "conflict_output": "bogus"}, headers=H).json()
    assert s["ignore_formatting"] is True and s["conflict_output"] == "ours"
    assert client.get("/api/settings").json()["ignore_formatting"] is True


def test_api_conflicts_keeps_decisions_and_error_shape(client, repo):
    repo.write("b.xlsx", factory.simple())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "f")
    repo.write("b.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 2)))
    repo.commit("t")
    repo.git("checkout", "-q", "main")
    repo.write("b.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 3)))
    repo.commit("o")
    repo.install_driver()
    repo.git("merge", "f", "--no-edit", check=False)
    r = str(repo.path)
    f = client.get("/api/conflicts", params={"repo": r}).json()["files"][0]
    sess = client.get(f"/api/merge/sessions/{f['session_id']}").json()
    client.post(f"/api/merge/sessions/{f['session_id']}/resolve",
                json={"conflict_id": sess["conflicts"][0]["id"], "choice": "theirs"}, headers=H)
    again = client.get("/api/conflicts", params={"repo": r}).json()["files"][0]
    assert again["session_id"] == f["session_id"] and again["unresolved_count"] == 0
    err = client.get(f"/api/merge/sessions/{f['session_id']}/sheet", params={"name": "Sheet1", "side": "bogus"})
    assert err.status_code == 400 and "message" in err.json()


def test_api_pick_folder(client, monkeypatch, tmp_path):
    from binarygit.services import dialogs

    class R:
        def __init__(self, out):
            self.stdout, self.stderr = out, ""
    monkeypatch.setattr(dialogs.subprocess, "run",
                        lambda *a, **k: R(json.dumps({"path": tmp_path.as_posix()})))
    assert client.post("/api/dialog/pick-folder", json={}).status_code == 403      # header guard
    r = client.post("/api/dialog/pick-folder", json={}, headers=H).json()
    assert r["path"] == str(tmp_path)
    monkeypatch.setattr(dialogs.subprocess, "run", lambda *a, **k: R(json.dumps({"path": None})))
    assert client.post("/api/dialog/pick-folder", json={}, headers=H).json()["path"] is None   # cancelled
    monkeypatch.setattr(dialogs.subprocess, "run", lambda *a, **k: R(json.dumps({"error": "no display"})))
    err = client.post("/api/dialog/pick-folder", json={}, headers=H)
    assert err.status_code == 400 and "type the path" in err.json()["message"]


def test_api_result_preview_undo_and_continue(client, repo):
    repo.install_driver()
    repo.commit("attrs", ".gitattributes")
    repo.write("b.xlsx", factory.build())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "f")
    repo.write("b.xlsx", factory.build(lambda wb: (wb["Sales"].__setitem__("B3", 2), wb["Sales"].__setitem__("C5", 9))))
    repo.commit("t")
    repo.git("checkout", "-q", "main")
    repo.write("b.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B3", 3)))
    repo.commit("o")
    repo.git("merge", "f", "--no-edit", check=False)
    r = str(repo.path)
    sid = client.get("/api/conflicts", params={"repo": r}).json()["files"][0]["session_id"]
    res = client.get(f"/api/merge/sessions/{sid}/result", params={"name": "Sales"}).json()
    assert res["cells"]["C5"]["v"] == 9 and res["cells"]["C5"]["o"] == "t"      # auto-merged from theirs
    assert res["cells"]["B3"]["v"] == 3                                          # unresolved: ours provisionally
    assert res["conflicts"][0]["ref"] == "B3" and not res["conflicts"][0]["resolved"]
    assert res["cells"]["D2"]["f"] == "=B2+C2"
    cid = client.get(f"/api/merge/sessions/{sid}").json()["conflicts"][0]["id"]
    sess = client.post(f"/api/merge/sessions/{sid}/resolve", json={"conflict_id": cid, "choice": "manual", "manual": "77"},
                       headers=H).json()
    assert sess["can_undo"] and sess["labels"]["operation"] == "merge"
    res = client.get(f"/api/merge/sessions/{sid}/result", params={"name": "Sales"}).json()
    assert res["cells"]["B3"]["v"] == 77 and res["cells"]["B3"]["o"] == "m" and res["conflicts"][0]["resolved"]
    sess = client.post(f"/api/merge/sessions/{sid}/undo", headers=H).json()
    assert sess["unresolved_count"] == 1 and not sess["can_undo"]
    cid = sess["conflicts"][0]["id"]
    client.post(f"/api/merge/sessions/{sid}/resolve", json={"conflict_id": cid, "choice": "theirs"}, headers=H)
    sess = client.post(f"/api/merge/sessions/{sid}/unresolve", json={"conflict_id": cid}, headers=H).json()
    assert sess["unresolved_count"] == 1
    client.post(f"/api/merge/sessions/{sid}/resolve-all", json={"choice": "theirs"}, headers=H)
    client.post(f"/api/merge/sessions/{sid}/apply", json={"confirm": True, "mark_resolved": True}, headers=H)
    assert client.post("/api/repo/continue", json={"repo": r}, headers=H).status_code == 409   # needs confirm
    done = client.post("/api/repo/continue", json={"repo": r, "confirm": True}, headers=H).json()
    assert done["ok"] and done["summary"]["merge"] is None

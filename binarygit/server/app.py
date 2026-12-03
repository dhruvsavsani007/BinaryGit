"""FastAPI application: REST API + WebSocket job channel + static GUI."""

from __future__ import annotations

import asyncio
import base64
import threading
import webbrowser
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from binarygit import __version__
from binarygit.core.errors import BinaryGitError, ConfirmationRequiredError
from binarygit.core.registry import find_plugin, plugins
from binarygit.git.repo import GitRepo
from binarygit.services import settings as settings_mod
from binarygit.services import workspace
from binarygit.services.report import diff_report, merge_report
from binarygit.services.sessions import manager

STATIC = Path(__file__).parent / "static"
MUTATION_HEADER = "x-binarygit"
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]", "testserver"}

app = FastAPI(title="BinaryGit", version=__version__)
DEFAULT_REPO: dict[str, str | None] = {"path": None}


# ---------------------------------------------------------------------------
# security & errors
# ---------------------------------------------------------------------------

@app.middleware("http")
async def guard(request: Request, call_next):
    host = (request.headers.get("host") or "").rsplit(":", 1)[0] if not (request.headers.get("host") or "").startswith("[") \
        else (request.headers.get("host") or "").split("]")[0] + "]"
    if host and host not in ALLOWED_HOSTS:
        return JSONResponse({"code": "forbidden", "message": "Host not allowed"}, status_code=403)
    if request.method in ("POST", "PUT", "DELETE", "PATCH") and request.headers.get(MUTATION_HEADER) != "1":
        return JSONResponse({"code": "forbidden", "message": f"Missing {MUTATION_HEADER} header"}, status_code=403)
    return await call_next(request)


@app.exception_handler(BinaryGitError)
async def bg_error(_, exc: BinaryGitError):
    status = 409 if isinstance(exc, ConfirmationRequiredError) else 400
    return JSONResponse(exc.to_dict(), status_code=status)


@app.exception_handler(HTTPException)
async def http_error(_, exc: HTTPException):
    return JSONResponse({"code": "http_" + str(exc.status_code), "message": str(exc.detail)},
                        status_code=exc.status_code)


@app.exception_handler(KeyError)
async def key_error(_, exc: KeyError):
    return JSONResponse({"code": "not_found", "message": f"Not found: {exc}"}, status_code=404)


@app.exception_handler(ValueError)
async def value_error(_, exc: ValueError):
    return JSONResponse({"code": "invalid", "message": str(exc)}, status_code=400)


def repo_of(path: str | None) -> GitRepo:
    p = path or DEFAULT_REPO["path"]
    if not p:
        raise HTTPException(400, "No repository selected")
    return GitRepo.discover(p, settings_mod.load().git_path)


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------

class OpenRepo(BaseModel):
    path: str


class Paths(BaseModel):
    repo: str | None = None
    paths: list[str]
    confirm: bool = False
    source: str | None = None


class Checkout(BaseModel):
    repo: str | None = None
    branch: str
    confirm: bool = False


class NewSession(BaseModel):
    repo: str | None = None
    path: str


class Resolve(BaseModel):
    conflict_id: str
    choice: str
    manual: str | None = None


class ResolveCategory(BaseModel):
    category: str
    choice: str


class ResolveAll(BaseModel):
    choice: str


class WholeFile(BaseModel):
    side: str | None = None


class Apply(BaseModel):
    confirm: bool = False
    mark_resolved: bool = False


class Upload(BaseModel):
    name: str
    old_b64: str
    new_b64: str
    ignore_formatting: bool = False


class UploadMerge(BaseModel):
    name: str
    base_b64: str | None = None
    ours_b64: str
    theirs_b64: str


# ---------------------------------------------------------------------------
# general
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health():
    from binarygit.git.install import status
    return {"version": __version__, "plugins": [p.info() for p in plugins()],
            "default_repo": DEFAULT_REPO["path"], "git": status(DEFAULT_REPO["path"]),
            "can_quit": bool(QUIT_HANDLERS)}


# set by the windowless launcher (binarygit gui): how to stop this process
QUIT_HANDLERS: list = []


@app.get("/api/ping")
def ping():
    """Cheap liveness check (the launcher uses it to find a running BinaryGit)."""
    return {"app": "binarygit", "version": __version__, "can_quit": bool(QUIT_HANDLERS)}


@app.post("/api/app/quit")
def quit_app():
    """Stop a BinaryGit started by ``binarygit gui`` (it has no console to close)."""
    if not QUIT_HANDLERS:
        raise HTTPException(400, "This BinaryGit was started from a console: stop it there (Ctrl+C)")
    for fn in list(QUIT_HANDLERS):
        threading.Timer(0.3, fn).start()           # answer the request first
    return {"ok": True}


@app.get("/api/settings")
def get_settings():
    return settings_mod.load().to_dict()


@app.put("/api/settings")
def put_settings(changes: dict[str, Any]):
    return settings_mod.update(changes).to_dict()


@app.get("/api/repos/recent")
def recent():
    out = []
    for p in settings_mod.load().recent_repos:
        out.append({"path": p, "exists": Path(p).exists()})
    return out


@app.post("/api/repo/open")
def open_repo(body: OpenRepo):
    repo = workspace.open_repo(body.path)
    DEFAULT_REPO["path"] = str(repo.root)
    return workspace.repo_summary(repo)


class PickFolder(BaseModel):
    initial: str | None = None


@app.post("/api/dialog/pick-folder")
def pick_folder(body: PickFolder):
    """Open the native folder picker on this machine (the server is local)."""
    from binarygit.services.dialogs import pick_folder as _pick
    return {"path": _pick(initial=body.initial or DEFAULT_REPO["path"])}


@app.get("/api/repo/summary")
def summary(repo: str | None = None):
    return workspace.repo_summary(repo_of(repo))


@app.get("/api/repo/branches")
def branches(repo: str | None = None):
    r = repo_of(repo)
    return {"current": r.current_branch(), "branches": r.branches()}


@app.get("/api/repo/log")
def log(repo: str | None = None, path: str | None = None, limit: int = 100, rev: str = "HEAD"):
    r = repo_of(repo)
    return [c.to_dict() for c in r.log(path, rev=rev, limit=min(limit, 1000))]


@app.get("/api/history/cell")
def history_cell(path: str, sheet: str, ref: str, repo: str | None = None, start: str = "WORKTREE", limit: int = 25):
    from binarygit.services.cellhistory import cell_history
    return cell_history(repo_of(repo), path, sheet, ref, start, limit)


@app.get("/api/repo/compare")
def compare(a: str, b: str = "WORKTREE", repo: str | None = None):
    return workspace.compare_revisions(repo_of(repo), a, b)


@app.post("/api/repo/stage")
def stage(body: Paths):
    repo_of(body.repo).stage(body.paths)
    return {"ok": True}


@app.post("/api/repo/unstage")
def unstage(body: Paths):
    repo_of(body.repo).unstage(body.paths)
    return {"ok": True}


@app.post("/api/repo/restore")
def restore(body: Paths):
    repo_of(body.repo).restore(body.paths, body.source, confirm=body.confirm)
    return {"ok": True}


class Confirm(BaseModel):
    repo: str | None = None
    confirm: bool = False


@app.post("/api/repo/continue")
def continue_op(body: Confirm):
    """Finish the merge / rebase step / cherry-pick / revert (creates a commit)."""
    r = repo_of(body.repo)
    out = r.continue_operation(confirm=body.confirm)
    return {"ok": True, "output": out, "summary": workspace.repo_summary(r)}


@app.post("/api/repo/abort")
def abort_op(body: Confirm):
    r = repo_of(body.repo)
    r.abort_operation(confirm=body.confirm)
    return {"ok": True, "summary": workspace.repo_summary(r)}


class MergeBranch(BaseModel):
    repo: str | None = None
    branch: str
    confirm: bool = False


class LockBody(BaseModel):
    path: str
    locked: bool = True
    force: bool = False
    repo: str | None = None


@app.get("/api/repo/locks")
def repo_locks(repo: str | None = None, refresh: bool = False):
    """Git LFS locks and a hint per changed / conflicted file (asks the LFS server: slow, cached)."""
    from binarygit.services.locks import file_hints
    r = repo_of(repo)
    status = r.status()
    paths = [fs.path for fs in status]
    return file_hints(r, paths, {fs.path for fs in status if fs.conflicted}, refresh)


@app.post("/api/repo/lock")
def repo_lock(body: LockBody):
    """``git lfs lock`` / ``git lfs unlock`` one file."""
    from binarygit.services.locks import set_lock
    r = repo_of(body.repo)
    r.safe_path(body.path)
    return set_lock(r, body.path, body.locked, body.force)


@app.get("/api/repo/merge-preview")
def merge_preview_ep(branch: str, repo: str | None = None):
    """What merging ``branch`` into the current branch would do (nothing is changed)."""
    from binarygit.services.mergepreview import merge_preview
    return merge_preview(repo_of(repo), branch)


@app.post("/api/repo/merge")
def merge_branch(body: MergeBranch):
    r = repo_of(body.repo)
    res = r.merge_branch(body.branch, confirm=body.confirm)
    res["summary"] = workspace.repo_summary(r)
    return res


@app.post("/api/repo/checkout")
def checkout(body: Checkout):
    repo_of(body.repo).checkout(body.branch, confirm=body.confirm)
    return {"ok": True}


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------

def _diff(repo, path, old, new, old_path, ignore_formatting, ignore_calculated):
    opts = {}
    if ignore_formatting is not None:
        opts["ignore_formatting"] = ignore_formatting
    if ignore_calculated is not None:
        opts["ignore_calculated"] = ignore_calculated
    return workspace.diff_file(repo_of(repo), path, old, new, old_path, opts)


@app.get("/api/diff")
def diff(path: str, old: str = "HEAD", new: str = "WORKTREE", repo: str | None = None, old_path: str | None = None,
         ignore_formatting: bool | None = None, ignore_calculated: bool | None = None):
    return _diff(repo, path, old, new, old_path, ignore_formatting, ignore_calculated).to_dict()


@app.get("/api/diff/report")
def diff_report_ep(path: str, old: str = "HEAD", new: str = "WORKTREE", repo: str | None = None,
                   old_path: str | None = None, format: str = "html"):
    fd = _diff(repo, path, old, new, old_path, None, None)
    data, mime = diff_report(fd, format)
    ext = {"text/html": "html", "application/json": "json", "text/csv": "csv", "text/markdown": "md"}[mime]
    name = Path(path).stem + f"-diff.{ext}"
    return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/diff/upload")
def diff_upload(body: Upload):
    old, new = base64.b64decode(body.old_b64), base64.b64decode(body.new_b64)
    plugin = find_plugin(body.name, new)
    fd = plugin.diff(old, new, body.name, "file A", "file B", {"ignore_formatting": body.ignore_formatting})
    fd.view.setdefault("plugin", plugin.name)
    return fd.to_dict()


# diffs prepared by `binarygit difftool` (one token per comparison)
PRESET_DIFFS: dict[str, dict] = {}
PRESET_FETCHED: set[str] = set()


def add_preset_diff(name: str, diff: dict) -> str:
    import secrets
    token = secrets.token_urlsafe(12)
    PRESET_DIFFS[token] = {"name": name, "diff": diff}
    return token


@app.get("/api/diff/preset/{token}")
def diff_preset(token: str):
    PRESET_FETCHED.add(token)
    return PRESET_DIFFS[token]


# ---------------------------------------------------------------------------
# conflicts & merge sessions
# ---------------------------------------------------------------------------

@app.get("/api/conflicts")
def conflicts(repo: str | None = None):
    r = repo_of(repo)
    out = []
    for c in r.conflicts():
        item = {"path": c["path"], "stages": sorted(c["stages"]), **workspace.format_of(c["path"])}
        if item["merge"] and 2 in c["stages"] and 3 in c["stages"]:
            try:
                e = manager.from_conflict(r, c["path"], reuse=True)   # keep unsaved decisions
                d = e.session.to_dict()
                item.update({"session_id": e.id, "conflict_count": d["conflict_count"],
                             "unresolved_count": d["unresolved_count"], "categories": d["categories"],
                             "auto_merged": len(d["notes"])})
            except BinaryGitError as exc:
                item["error"] = str(exc)
        out.append(item)
    return {"merge": r.merge_in_progress(), "files": out}


@app.post("/api/merge/sessions")
def new_session(body: NewSession):
    return manager.from_conflict(repo_of(body.repo), body.path).to_dict()


@app.post("/api/merge/upload")
def merge_upload(body: UploadMerge):
    base = base64.b64decode(body.base_b64) if body.base_b64 else None
    e = manager.from_bytes(base, base64.b64decode(body.ours_b64), base64.b64decode(body.theirs_b64), body.name)
    return e.to_dict()


@app.get("/api/merge/sessions/{sid}")
def get_session(sid: str):
    return manager.get(sid).to_dict()


@app.post("/api/merge/sessions/{sid}/resolve")
def resolve(sid: str, body: Resolve):
    manager.resolve(sid, body.conflict_id, body.choice, body.manual)
    return manager.get(sid).to_dict()


@app.post("/api/merge/sessions/{sid}/resolve-category")
def resolve_category(sid: str, body: ResolveCategory):
    n = manager.resolve_category(sid, body.category, body.choice)
    d = manager.get(sid).to_dict()
    d["changed"] = n
    return d


@app.post("/api/merge/sessions/{sid}/resolve-all")
def resolve_all(sid: str, body: ResolveAll):
    n = manager.resolve_all(sid, body.choice)
    d = manager.get(sid).to_dict()
    d["changed"] = n
    return d


@app.post("/api/merge/sessions/{sid}/whole-file")
def whole_file(sid: str, body: WholeFile):
    manager.use_whole_file(sid, body.side)
    return manager.get(sid).to_dict()


class Unresolve(BaseModel):
    conflict_id: str


@app.post("/api/merge/sessions/{sid}/undo")
def undo(sid: str):
    n = manager.undo(sid)
    d = manager.get(sid).to_dict()
    d["changed"] = n
    return d


@app.post("/api/merge/sessions/{sid}/unresolve")
def unresolve(sid: str, body: Unresolve):
    manager.unresolve(sid, body.conflict_id)
    return manager.get(sid).to_dict()


@app.post("/api/merge/sessions/{sid}/preview")
def preview(sid: str):
    return manager.preview(sid)


@app.post("/api/merge/sessions/{sid}/apply")
def apply(sid: str, body: Apply):
    res = manager.apply(sid, confirm=body.confirm, mark_resolved=body.mark_resolved,
                        backup=settings_mod.load().create_backups)
    return {"applied": res, "session": manager.get(sid).to_dict()}


@app.get("/api/merge/sessions/{sid}/report")
def session_report(sid: str, format: str = "html"):
    data, mime = merge_report(manager.get(sid).to_dict(), format)
    ext = {"text/html": "html", "application/json": "json", "text/markdown": "md"}[mime]
    return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="merge-report.{ext}"'})


@app.get("/api/merge/sessions/{sid}/download")
def session_download(sid: str):
    e = manager.get(sid)
    data = manager.build(sid)
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{Path(e.path).name}"'})


@app.get("/api/merge/sessions/{sid}/sheet")
def session_sheet(sid: str, name: str, side: str = "ours", around: str | None = None, radius: int = 6):
    """Cells of one sheet in base/ours/theirs (Excel sessions) for the
    three-way comparison grid.  ``around`` limits output to a window."""
    from binarygit.formats.excel.merge import ExcelMergeSession
    from binarygit.formats.excel.refs import parse_ref, ref as a1
    e = manager.get(sid)
    s = e.session
    if not isinstance(s, ExcelMergeSession):
        raise HTTPException(400, "Sheet view is only available for Excel sessions")
    wb = {"base": s.b, "ours": s.o, "theirs": s.t}.get(side)
    if wb is None:
        raise HTTPException(400, "side must be base|ours|theirs")
    sheet = wb.sheet(name)
    if sheet is None:
        # try by output name -> side name
        for key, out in s.sheets.items():
            if out.name == name:
                sh = s.side_sheet[{"base": "b", "ours": "o", "theirs": "t"}[side]].get(key)
                sheet = sh
                break
    if sheet is None:
        return {"name": name, "side": side, "exists": False, "cells": {}}
    cells = sheet.cells
    if around:
        r0, c0 = parse_ref(around)
        cells = {k: v for k, v in cells.items() if abs(k[0] - r0) <= radius and abs(k[1] - c0) <= radius}
    return {"name": sheet.name, "side": side, "exists": True,
            "cells": {a1(r, c): cell.to_view() for (r, c), cell in list(cells.items())[:20000]}}


@app.get("/api/merge/sessions/{sid}/result-diff")
def session_result_diff(sid: str, against: str = "ours"):
    """Any format: the merged file (current choices) diffed against ours / theirs / base."""
    return manager.result_diff(sid, against)


@app.get("/api/merge/sessions/{sid}/result")
def session_result(sid: str, name: str | None = None):
    """The merged sheet as it will be written (current choices; unresolved
    conflicts show ours provisionally), with the origin of every cell."""
    from binarygit.formats.excel.merge import ExcelMergeSession
    from binarygit.formats.excel.refs import ref as a1
    s = manager.get(sid).session
    if not isinstance(s, ExcelMergeSession):
        raise HTTPException(400, "Result preview is only available for Excel sessions")
    if s.whole_file_choice:
        wb = s.o if s.whole_file_choice == "ours" else s.t
        names = [sh.name for sh in wb.sheets]
        sheet = wb.sheet(name) if name in names else (wb.sheets[0] if wb.sheets else None)
        origin = "o" if s.whole_file_choice == "ours" else "t"
        cells = {}
        if sheet is not None:
            for (r, c), cell in list(sheet.cells.items())[:60000]:
                v = cell.to_view()
                v["o"] = origin
                cells[a1(r, c)] = v
        return {"sheets": [{"name": n, "removed": False} for n in names], "name": sheet.name if sheet else None,
                "cells": cells, "merged": sorted(sheet.merged) if sheet else [], "conflicts": [],
                "whole_file": s.whole_file_choice}
    live = [s.sheets[k] for k in s.order if k in s.sheets]
    out = next((x for x in live if x.name == name), None) or next((x for x in live if not x.removed), None)
    cells = {}
    if out is not None:
        for (r, c), cell in list(out.cells.items())[:60000]:
            v = cell.to_view()
            origin = (cell.origin or "o")
            if cell.formula is not None:
                v["f"] = "=" + (s.to_output(cell.formula, origin, out.key) or "")
            v["o"] = origin
            cells[a1(r, c)] = v
    conflicts = [{"id": c.id, "ref": c.ref, "category": c.category, "resolved": c.resolved, "resolution": c.resolution}
                 for c in s.conflicts if out is not None and c.sheet == out.name and c.ref]
    return {"sheets": [{"name": x.name, "removed": x.removed} for x in live], "name": out.name if out else None,
            "removed": out.removed if out else False, "cells": cells, "merged": sorted(out.merged) if out else [],
            "conflicts": conflicts, "whole_file": None}


@app.delete("/api/merge/sessions/{sid}")
def drop_session(sid: str):
    manager.drop(sid)
    return {"ok": True}


# ---------------------------------------------------------------------------
# WebSocket job channel for long-running comparisons / merges
# ---------------------------------------------------------------------------

@app.websocket("/ws/jobs")
async def jobs(ws: WebSocket):
    host = (ws.headers.get("host") or "").rsplit(":", 1)[0]
    if host and host not in ALLOWED_HOSTS:
        await ws.close(code=4403)
        return
    await ws.accept()
    loop = asyncio.get_running_loop()
    try:
        while True:
            msg = await ws.receive_json()
            job_id = msg.get("id")
            action = msg.get("action")
            params = msg.get("params") or {}

            async def progress(stage: str, pct: int, job_id=job_id):
                await ws.send_json({"id": job_id, "type": "progress", "stage": stage, "percent": pct})

            try:
                await progress("started", 5)
                if action == "diff":
                    await progress("loading versions", 20)
                    result = await loop.run_in_executor(None, lambda params=params: _diff(
                        params.get("repo"), params["path"], params.get("old", "HEAD"), params.get("new", "WORKTREE"),
                        params.get("old_path"), params.get("ignore_formatting"), params.get("ignore_calculated")).to_dict())
                elif action == "merge_session":
                    await progress("analysing three versions", 20)
                    result = await loop.run_in_executor(None, lambda params=params: manager.from_conflict(
                        repo_of(params.get("repo")), params["path"]).to_dict())
                elif action == "preview":
                    await progress("building merged workbook", 30)
                    result = await loop.run_in_executor(None, lambda params=params: manager.preview(params["session_id"]))
                else:
                    raise ValueError(f"unknown action {action!r}")
                await progress("done", 100)
                await ws.send_json({"id": job_id, "type": "result", "data": result})
            except BinaryGitError as exc:
                await ws.send_json({"id": job_id, "type": "error", "error": exc.to_dict()})
            except HTTPException as exc:
                await ws.send_json({"id": job_id, "type": "error",
                                    "error": {"code": "http_" + str(exc.status_code), "message": str(exc.detail)}})
            except Exception as exc:  # noqa: BLE001
                await ws.send_json({"id": job_id, "type": "error", "error": {"code": "error", "message": str(exc)}})
    except WebSocketDisconnect:
        return


# ---------------------------------------------------------------------------
# static GUI
# ---------------------------------------------------------------------------

if (STATIC / "assets").exists():
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")


@app.get("/{full_path:path}", include_in_schema=False)
def spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(404)
    index = STATIC / "index.html"
    if index.exists():
        return FileResponse(index)
    return Response("<h1>BinaryGit</h1><p>The web UI has not been built. Run <code>npm run build</code> in "
                    "<code>frontend/</code>. The REST API is available under <code>/api</code> "
                    "(see <a href='/docs'>/docs</a>).</p>", media_type="text/html")


def start_background(repo: str | None = None, port: int = 0):
    """Serve the GUI from a background thread (mergetool / difftool).
    Returns (base url, uvicorn server); set ``server.should_exit`` to stop."""
    import socket
    import time

    import uvicorn
    if repo:
        DEFAULT_REPO["path"] = str(GitRepo.discover(repo, settings_mod.load().git_path).root)
    if not port:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("the GUI server did not start")
    return f"http://127.0.0.1:{port}/", server


def run(host: str = "127.0.0.1", port: int = 8765, repo: str | None = None, open_browser: bool = True):
    import uvicorn
    if repo:
        DEFAULT_REPO["path"] = str(GitRepo.discover(repo, settings_mod.load().git_path).root)
        settings_mod.remember_repo(DEFAULT_REPO["path"])
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("WARNING: binding to a non-loopback address exposes repository access to the network.")
        ALLOWED_HOSTS.add(host)
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/"
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    print(f"BinaryGit {__version__} running at {url}")
    uvicorn.run(app, host=host, port=port, log_level="warning")

"""Merge-session management for repositories with conflicted binary files.

Apply flow (never skips a step):
  1. build the merged output from the resolved session (in memory)
  2. validate it (structure, plan conformance, independent reader)
  3. require explicit confirmation
  4. back up the current working-tree file to .git/binarygit/backups/
  5. write atomically (temp file + rename) and verify the bytes on disk
  6. only if requested *and* confirmed: ``git add`` to mark the conflict resolved
"""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field

from binarygit.core.errors import BinaryGitError, ConfirmationRequiredError, MergeError, ValidationFailedError
from binarygit.core.model import MergeSession
from binarygit.core.registry import find_plugin
from binarygit.git.driver import atomic_write, report_path
from binarygit.git.repo import GitRepo
from binarygit.services import settings as settings_mod


@dataclass
class SessionEntry:
    id: str
    repo: GitRepo
    path: str
    session: MergeSession
    created: float = field(default_factory=time.time)
    stage_shas: dict = field(default_factory=dict)
    applied: dict | None = None
    log: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = self.session.to_dict()
        d.update({"id": self.id, "repo": str(self.repo.root), "path": self.path, "created": self.created,
                  "applied": self.applied, "has_base": 1 in self.stage_shas})
        return d


class SessionManager:
    def __init__(self):
        self._sessions: dict[str, SessionEntry] = {}
        self._lock = threading.RLock()

    # ---- creation -----------------------------------------------------
    def from_conflict(self, repo: GitRepo, path: str, reuse: bool = False) -> SessionEntry:
        info = next((c for c in repo.conflicts() if c["path"] == path), None)
        if info is None:
            raise BinaryGitError(f"{path} is not in a conflicted state")
        stages = info["stages"]
        if reuse:
            with self._lock:
                for e in self._sessions.values():
                    if e.repo is not None and e.repo.root == repo.root and e.path == path                             and e.stage_shas == stages and e.applied is None:
                        return e
        if 2 not in stages or 3 not in stages:
            raise MergeError(f"{path}: one side deleted the file (stages present: {sorted(stages)}); "
                             f"use git to keep or remove it")
        base = repo.stage_blob(path, 1) if 1 in stages else None
        ours = repo.stage_blob(path, 2)
        theirs = repo.stage_blob(path, 3)
        plugin = find_plugin(path, ours)
        if not plugin.capabilities.merge:
            raise MergeError(f"{plugin.label} files cannot be merged; choose ours or theirs with git checkout --ours/--theirs")
        session = plugin.merge(base, ours, theirs, path, settings_mod.load().merge_options())
        entry = SessionEntry(uuid.uuid4().hex[:12], repo, path, session, stage_shas=stages)
        with self._lock:
            # replace older sessions for the same file
            for k in [k for k, e in self._sessions.items() if e.repo.root == repo.root and e.path == path]:
                del self._sessions[k]
            self._sessions[entry.id] = entry
        return entry

    def from_bytes(self, base: bytes | None, ours: bytes, theirs: bytes, path: str, repo: GitRepo | None = None) -> SessionEntry:
        plugin = find_plugin(path, ours)
        session = plugin.merge(base, ours, theirs, path, settings_mod.load().merge_options())
        entry = SessionEntry(uuid.uuid4().hex[:12], repo, path, session)  # type: ignore[arg-type]
        with self._lock:
            self._sessions[entry.id] = entry
        return entry

    def get(self, sid: str) -> SessionEntry:
        with self._lock:
            if sid not in self._sessions:
                raise KeyError(sid)
            return self._sessions[sid]

    def list(self) -> list[SessionEntry]:
        with self._lock:
            return list(self._sessions.values())

    def drop(self, sid: str) -> None:
        with self._lock:
            self._sessions.pop(sid, None)

    # ---- resolution ---------------------------------------------------
    def resolve(self, sid: str, conflict_id: str, choice: str, manual: str | None = None) -> dict:
        e = self.get(sid)
        with self._lock:
            c = e.session.resolve(conflict_id, choice, manual)
            e.log.append({"t": time.time(), "conflict": conflict_id, "choice": choice, "manual": manual})
            return c.to_dict()

    def resolve_category(self, sid: str, category: str, choice: str) -> int:
        e = self.get(sid)
        with self._lock:
            n = e.session.resolve_category(category, choice)
            e.log.append({"t": time.time(), "category": category, "choice": choice, "count": n})
            return n

    def resolve_all(self, sid: str, choice: str) -> int:
        e = self.get(sid)
        with self._lock:
            n = e.session.resolve_all(choice)
            e.log.append({"t": time.time(), "all": True, "choice": choice, "count": n})
            return n

    # ---- output -------------------------------------------------------
    def preview(self, sid: str) -> dict:
        e = self.get(sid)
        with self._lock:
            if not e.session.is_complete:
                return {"ok": False, "errors": [f"{len(e.session.unresolved)} conflict(s) still unresolved"],
                        "warnings": [], "checks": []}
            data = e.session.build_output()
            rep = e.session.validate(data)
            d = rep.to_dict()
            d["size"] = len(data)
            return d

    def build(self, sid: str) -> bytes:
        e = self.get(sid)
        with self._lock:
            return e.session.build_output()

    def apply(self, sid: str, confirm: bool, mark_resolved: bool = False, backup: bool = True) -> dict:
        e = self.get(sid)
        if e.repo is None:
            raise BinaryGitError("This session is not attached to a repository; download the output instead")
        with self._lock:
            if not e.session.is_complete:
                raise MergeError(f"{len(e.session.unresolved)} conflict(s) are still unresolved")
            data = e.session.build_output()
            rep = e.session.validate(data)
            if not rep.ok:
                raise ValidationFailedError("Merged output failed validation: " + "; ".join(rep.errors[:5]))
            if not confirm:
                raise ConfirmationRequiredError("Writing the resolved file requires explicit confirmation")
            # the conflict must still be the one we analysed
            cur = next((c for c in e.repo.conflicts() if c["path"] == e.path), None)
            if cur is None or cur["stages"] != e.stage_shas:
                raise MergeError(f"{e.path} changed since the merge session was created; reopen the conflict")
            target = e.repo.safe_path(e.path)
            git_dir = e.repo.git_dir
            backup_path = None
            if backup and target.exists():
                stamp = time.strftime("%Y%m%d-%H%M%S")
                backup_path = git_dir / "binarygit" / "backups" / stamp / e.path
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(target, data)
            if hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(data).digest():
                raise MergeError("Written file does not match the validated output")
            staged = False
            if mark_resolved:
                e.repo.mark_resolved(e.path, confirm=True)
                staged = True
                rp = report_path(git_dir, e.path)
                if rp.exists():
                    rp.unlink()
            # audit log of decisions
            audit = git_dir / "binarygit" / "resolutions" / f"{e.id}.json"
            audit.parent.mkdir(parents=True, exist_ok=True)
            audit.write_text(json.dumps({"path": e.path, "decisions": e.log,
                                         "conflicts": [c.to_dict() for c in e.session.conflicts],
                                         "validation": rep.to_dict()}, indent=2, default=str), encoding="utf-8")
            e.applied = {"time": time.time(), "backup": str(backup_path) if backup_path else None,
                         "staged": staged, "validation": rep.to_dict(), "bytes": len(data)}
            return e.applied


manager = SessionManager()

"""Merge-session management for repositories with conflicted binary files.

Decisions
---------
Every resolution is recorded as a *decision* keyed by a stable conflict key
(category, sheet, ref, description) rather than the runtime conflict id, and
saved to ``.git/binarygit/sessions/`` after every change.  Reopening the
conflict (even after the server restarted) replays the saved decisions, as
long as the index stages are still the ones the decisions were made for.
Undo and "un-resolve" rebuild the merge from the three versions and replay
the remaining decisions, so they are exact.

Apply flow (never skips a step):
  1. build the merged output from the resolved session (in memory)
  2. validate it (structure, plan conformance, independent readers)
  3. require explicit confirmation
  4. back up the current working-tree file to .git/binarygit/backups/
  5. write atomically (temp file + rename) and verify the bytes on disk
  6. only if requested *and* confirmed: ``git add`` to mark the conflict resolved
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from binarygit.core.errors import BinaryGitError, ConfirmationRequiredError, MergeError, ValidationFailedError
from binarygit.core.model import Conflict, MergeSession
from binarygit.core.registry import find_plugin
from binarygit.git.driver import atomic_write, report_path
from binarygit.git.repo import GitRepo
from binarygit.services import settings as settings_mod


def conflict_keys(session: MergeSession) -> dict[str, str]:
    """conflict id -> stable key (identical across rebuilds of the same merge)."""
    seen: dict[str, int] = {}
    out = {}
    for c in session.conflicts:
        base = f"{c.category}|{c.sheet or ''}|{c.ref or ''}|{c.description}"
        n = seen.get(base, 0)
        seen[base] = n + 1
        out[c.id] = f"{base}#{n}"
    return out


@dataclass
class SessionEntry:
    id: str
    repo: GitRepo | None
    path: str
    session: MergeSession
    inputs: tuple = ()                    # (base, ours, theirs) bytes - for exact rebuilds
    created: float = field(default_factory=time.time)
    stage_shas: dict = field(default_factory=dict)
    applied: dict | None = None
    decisions: list[dict] = field(default_factory=list)   # {action, key|whole, choice, manual}
    restored: int = 0
    labels: dict = field(default_factory=dict)

    @property
    def action_count(self) -> int:
        return len({d["action"] for d in self.decisions})

    def to_dict(self) -> dict:
        d = self.session.to_dict()
        d.update({"id": self.id, "repo": str(self.repo.root) if self.repo else None, "path": self.path,
                  "created": self.created, "applied": self.applied, "has_base": 1 in self.stage_shas,
                  "can_undo": bool(self.decisions), "restored_decisions": self.restored,
                  "labels": self.labels})
        return d


class SessionManager:
    def __init__(self):
        self._sessions: dict[str, SessionEntry] = {}
        self._lock = threading.RLock()
        self.applied_log: list[tuple[str, str]] = []      # (repo root, path) written by apply()

    # ---- creation -----------------------------------------------------
    @staticmethod
    def _build(inputs: tuple, path: str) -> MergeSession:
        base, ours, theirs = inputs
        plugin = find_plugin(path, ours)
        if not plugin.capabilities.merge:
            raise MergeError(f"{plugin.label} files cannot be merged; choose ours or theirs with git checkout --ours/--theirs")
        return plugin.merge(base, ours, theirs, path, settings_mod.load().merge_options())

    def from_conflict(self, repo: GitRepo, path: str, reuse: bool = False) -> SessionEntry:
        info = next((c for c in repo.conflicts() if c["path"] == path), None)
        if info is None:
            raise BinaryGitError(f"{path} is not in a conflicted state")
        stages = info["stages"]
        if reuse:
            with self._lock:
                for e in self._sessions.values():
                    if e.repo is not None and e.repo.root == repo.root and e.path == path \
                            and e.stage_shas == stages and e.applied is None:
                        return e
        if 2 not in stages or 3 not in stages:
            raise MergeError(f"{path}: one side deleted the file (stages present: {sorted(stages)}); "
                             f"use git to keep or remove it")
        inputs = (repo.stage_blob(path, 1) if 1 in stages else None, repo.stage_blob(path, 2), repo.stage_blob(path, 3))
        session = self._build(inputs, path)
        entry = SessionEntry(uuid.uuid4().hex[:12], repo, path, session, inputs=inputs, stage_shas=stages,
                             labels=operation_labels(repo))
        self._restore(entry)
        with self._lock:
            # replace older sessions for the same file
            for k in [k for k, e in self._sessions.items() if e.repo and e.repo.root == repo.root and e.path == path]:
                del self._sessions[k]
            self._sessions[entry.id] = entry
        return entry

    def from_bytes(self, base: bytes | None, ours: bytes, theirs: bytes, path: str, repo: GitRepo | None = None) -> SessionEntry:
        inputs = (base, ours, theirs)
        entry = SessionEntry(uuid.uuid4().hex[:12], repo, path, self._build(inputs, path), inputs=inputs,
                             labels={"ours": "file B (ours)", "theirs": "file C (theirs)", "base": "file A (base)"})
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

    # ---- decisions: record, persist, replay ---------------------------------
    def _record(self, e: SessionEntry, items: list[dict]) -> None:
        action = max((d["action"] for d in e.decisions), default=0) + 1
        for it in items:
            e.decisions.append(dict(it, action=action, t=time.time()))
        self._save(e)

    def resolve(self, sid: str, conflict_id: str, choice: str, manual: str | None = None) -> dict:
        e = self.get(sid)
        with self._lock:
            key = conflict_keys(e.session)[conflict_id]
            c = e.session.resolve(conflict_id, choice, manual)
            self._record(e, [{"key": key, "choice": choice, "manual": manual}])
            return c.to_dict()

    def _resolve_many(self, e: SessionEntry, picked: list[Conflict], choice: str) -> int:
        keys = conflict_keys(e.session)
        items = []
        for c in picked:
            e.session.resolve(c.id, choice)
            items.append({"key": keys[c.id], "choice": choice, "manual": None})
        if items:
            self._record(e, items)     # one undoable action
        return len(items)

    def resolve_category(self, sid: str, category: str, choice: str) -> int:
        e = self.get(sid)
        with self._lock:
            picked = [c for c in e.session.conflicts if c.category == category and not c.resolved and choice in c.options]
            return self._resolve_many(e, picked, choice)

    def resolve_all(self, sid: str, choice: str) -> int:
        e = self.get(sid)
        with self._lock:
            picked = [c for c in e.session.conflicts if not c.resolved and choice in c.options]
            return self._resolve_many(e, picked, choice)

    def use_whole_file(self, sid: str, side: str | None) -> None:
        e = self.get(sid)
        with self._lock:
            e.session.use_whole_file(side)
            self._record(e, [{"whole": side}])

    def undo(self, sid: str) -> int:
        """Undo the most recent action (a single resolution, a whole category,
        resolve-all or a whole-file choice).  Returns the number of decisions removed."""
        e = self.get(sid)
        with self._lock:
            if not e.decisions:
                return 0
            last = max(d["action"] for d in e.decisions)
            keep = [d for d in e.decisions if d["action"] != last]
            removed = len(e.decisions) - len(keep)
            self._rebuild(e, keep)
            return removed

    def unresolve(self, sid: str, conflict_id: str) -> None:
        e = self.get(sid)
        with self._lock:
            key = conflict_keys(e.session)[conflict_id]
            self._rebuild(e, [d for d in e.decisions if d.get("key") != key])

    def _rebuild(self, e: SessionEntry, decisions: list[dict]) -> None:
        session = self._build(e.inputs, e.path)
        applied = self._replay(session, decisions)
        e.session = session
        e.decisions = applied
        self._save(e)

    @staticmethod
    def _replay(session: MergeSession, decisions: list[dict]) -> list[dict]:
        """Apply decisions in their original order; returns those that applied."""
        by_key = {k: cid for cid, k in conflict_keys(session).items()}
        applied = []
        for d in decisions:
            try:
                if "whole" in d:
                    session.use_whole_file(d["whole"])
                else:
                    cid = by_key.get(d["key"])
                    if cid is None:
                        continue
                    session.resolve(cid, d["choice"], d.get("manual"))
                applied.append(d)
            except (ValueError, KeyError):
                continue
        return applied

    # ---- persistence ---------------------------------------------------------
    @staticmethod
    def _store_path(e: SessionEntry) -> Path | None:
        if e.repo is None:
            return None
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", e.path)
        return e.repo.git_dir / "binarygit" / "sessions" / f"{safe}.json"

    def _save(self, e: SessionEntry) -> None:
        p = self._store_path(e)
        if p is None:
            return
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps({"path": e.path, "stages": {str(k): v for k, v in e.stage_shas.items()},
                                       "decisions": e.decisions, "saved": time.time()}, indent=1, default=str),
                           encoding="utf-8")
            tmp.replace(p)
        except OSError:
            pass

    def _restore(self, e: SessionEntry) -> None:
        p = self._store_path(e)
        if p is None or not p.exists():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if data.get("path") != e.path or {int(k): v for k, v in data.get("stages", {}).items()} != e.stage_shas:
            try:
                p.unlink()        # decisions were made for a different conflict
            except OSError:
                pass
            return
        e.decisions = self._replay(e.session, data.get("decisions", []))
        e.restored = len(e.decisions)

    def _forget(self, e: SessionEntry) -> None:
        p = self._store_path(e)
        if p is not None and p.exists():
            try:
                p.unlink()
            except OSError:
                pass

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

    def result_diff(self, sid: str, against: str = "ours") -> dict:
        """The merged file as it would be written now (unresolved conflicts
        keep ours provisionally), compared with ours, theirs or base by the
        format's own diff - the merged-result preview of every format."""
        from binarygit.core.registry import find_plugin
        e = self.get(sid)
        names = {"base": 0, "ours": 1, "theirs": 2}
        if against not in names:
            raise BinaryGitError("compare the result with ours, theirs or base")
        with self._lock:
            data = e.session.build_output(allow_unresolved=True)
            unresolved = len(e.session.unresolved)
        inputs = e.inputs or (None, None, None)
        old = inputs[names[against]] if len(inputs) == 3 else None
        if old is None and against == "base":
            raise BinaryGitError("there is no common ancestor to compare with")
        plugin = find_plugin(e.path, data)
        label = e.labels.get(against) or against
        fd = plugin.diff(old, data, e.path, label, "merged result")
        d = fd.to_dict()
        d["unresolved"] = unresolved
        d["against"] = against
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
                self._forget(e)          # the conflict is gone; saved decisions are no longer needed
            # audit log of decisions
            audit = git_dir / "binarygit" / "resolutions" / f"{e.id}.json"
            audit.parent.mkdir(parents=True, exist_ok=True)
            audit.write_text(json.dumps({"path": e.path, "decisions": e.decisions,
                                         "conflicts": [c.to_dict() for c in e.session.conflicts],
                                         "validation": rep.to_dict()}, indent=2, default=str), encoding="utf-8")
            self.applied_log.append((str(e.repo.root), e.path))
            e.applied = {"time": time.time(), "backup": str(backup_path) if backup_path else None,
                         "staged": staged, "validation": rep.to_dict(), "bytes": len(data)}
            return e.applied


def operation_labels(repo: GitRepo) -> dict:
    """Human labels for ours/theirs, which mean different things in a merge,
    a rebase and a cherry-pick/revert."""
    op = repo.merge_in_progress() or {}
    kind = op.get("kind")
    branch = repo.current_branch() or "HEAD"

    def describe(rev: str | None) -> str:
        if not rev:
            return "?"
        out = repo.text("log", "-1", "--format=%h %s", rev, check=False).strip()
        return out or rev[:10]

    if kind == "merge":
        heads = op.get("heads") or []
        return {"operation": "merge", "ours": f"{branch} (current branch)",
                "theirs": f"{describe(heads[0]) if heads else '?'} (being merged)", "base": "common ancestor"}
    if kind == "rebase":
        onto = describe("HEAD")
        return {"operation": "rebase", "ours": f"{onto} (upstream you are rebasing onto)",
                "theirs": f"{describe(op.get('commit'))} (your commit being replayed)", "base": "parent of your commit",
                "note": "During a rebase Git swaps the roles: 'ours' is the upstream, 'theirs' is your own commit."}
    if kind in ("cherry-pick", "revert"):
        heads = op.get("heads") or []
        what = "being cherry-picked" if kind == "cherry-pick" else "being reverted"
        return {"operation": kind, "ours": f"{branch} (current branch)",
                "theirs": f"{describe(heads[0]) if heads else '?'} ({what})",
                "base": "parent of that commit" if kind == "cherry-pick" else "the reverted commit"}
    return {"operation": kind or "conflict", "ours": "ours (stage 2)", "theirs": "theirs (stage 3)", "base": "base (stage 1)"}


manager = SessionManager()

"""Git LFS file locks: who is editing which binary file.

Two people editing the same workbook on different branches is what makes a
merge necessary at all.  Git LFS can *lock* files on the server (``git lfs
lock budget.xlsx``) and make files marked ``lockable`` in ``.gitattributes``
read-only until you lock them.  This module reads that state and turns it
into hints:

* ``locked_by_other`` - someone else holds the lock: your changes to the file
  will conflict with theirs (and the server refuses your push);
* ``locked_by_you`` - you hold the lock: remember to unlock after pushing;
* ``lockable`` - the file is marked lockable but nobody holds the lock: lock it
  before editing;
* ``suggest_lockable`` - a binary file that is not lockable and is in
  conflict right now: marking such files lockable avoids the next conflict.

Asking the LFS server for locks needs the network, so results are cached for a
minute and the locally cached list (``git lfs locks --cached``) is used when
the server cannot be reached.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field

from binarygit.core.errors import BinaryGitError, GitError
from binarygit.git.repo import GitRepo

CACHE_SECONDS = 60
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


@dataclass
class LfsLock:
    id: str
    path: str
    owner: str
    locked_at: str = ""
    mine: bool | None = None          # None: the server did not say

    def to_dict(self) -> dict:
        return {"id": self.id, "path": self.path, "owner": self.owner, "locked_at": self.locked_at, "mine": self.mine}


@dataclass
class LockState:
    available: bool                    # git-lfs installed
    source: str = "none"               # "server" | "cached" | "none"
    error: str | None = None
    locks: list[LfsLock] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"available": self.available, "source": self.source, "error": self.error,
                "locks": [x.to_dict() for x in self.locks]}


def lfs_available(repo: GitRepo) -> bool:
    try:
        return repo.run("lfs", "version", check=False).decode(errors="replace").lower().startswith("git-lfs")
    except Exception:  # noqa: BLE001
        return False


def _parse(raw: bytes, me: str | None) -> list[LfsLock]:
    """``git lfs locks --json`` (a list) or ``--verify --json`` ({ours, theirs})."""
    data = json.loads(raw.decode("utf-8") or "[]")
    out: list[LfsLock] = []
    groups = [(data.get("ours") or [], True), (data.get("theirs") or [], False)] if isinstance(data, dict) \
        else [(data, None)]
    for items, mine in groups:
        for it in items:
            owner = (it.get("owner") or {}).get("name", "") if isinstance(it.get("owner"), dict) else str(it.get("owner", ""))
            m = mine if mine is not None else (owner == me if me else None)
            out.append(LfsLock(str(it.get("id", "")), it.get("path", ""), owner, it.get("locked_at", ""), m))
    return out


def read_locks(repo: GitRepo, refresh: bool = False) -> LockState:
    """Locks on the LFS server (cached for a minute); the local cache when offline."""
    key = str(repo.root)
    with _lock:
        hit = _cache.get(key)
        if hit and not refresh and time.time() - hit[0] < CACHE_SECONDS:
            return _state_from(hit[1])
    if not lfs_available(repo):
        return LockState(False, error="git-lfs is not installed")
    me = repo.text("config", "user.name", check=False).strip() or None
    st = LockState(True)
    for args, source in ((("lfs", "locks", "--verify", "--json"), "server"), (("lfs", "locks", "--json"), "server"),
                         (("lfs", "locks", "--cached", "--json"), "cached")):
        try:
            st.locks = _parse(repo.run(*args), me)
            st.source = source
            st.error = None
            break
        except GitError as exc:
            st.error = str(exc).split(" failed: ", 1)[-1]
        except (ValueError, AttributeError):
            st.error = "git lfs locks gave an answer that is not JSON"
    if st.source == "none":
        st.locks = []
    with _lock:
        _cache[key] = (time.time(), st.to_dict())
    return st


def _state_from(d: dict) -> LockState:
    return LockState(d["available"], d["source"], d["error"], [LfsLock(**x) for x in d["locks"]])


def uses_lfs(repo: GitRepo) -> bool:
    """The repository stores files in LFS or marks files lockable (.gitattributes)."""
    try:
        text = (repo.root / ".gitattributes").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return "filter=lfs" in text or "lockable" in text


def lockable(repo: GitRepo, paths: list[str]) -> set[str]:
    """Paths whose ``lockable`` attribute is set."""
    if not paths:
        return set()
    out = repo.run("check-attr", "-z", "lockable", "--", *paths, check=False).decode("utf-8", "replace").split("\0")
    res = set()
    for i in range(0, len(out) - 2, 3):
        if out[i + 2] == "set":
            res.add(out[i])
    return res


def file_hints(repo: GitRepo, paths: list[str], conflicted: set[str] | None = None, refresh: bool = False) -> dict:
    """{available, source, error, locks, files: {path: {state, owner, message}}}"""
    from binarygit.core.registry import is_supported
    lk = lockable(repo, paths)
    if lk or uses_lfs(repo):
        st = read_locks(repo, refresh)
    else:                                    # no LFS here: nothing to ask a server about
        st = LockState(lfs_available(repo), "none")
    by_path = {x.path: x for x in st.locks}
    files: dict[str, dict] = {}
    for p in paths:
        lock = by_path.get(p)
        if lock is not None and lock.mine is False:
            files[p] = {"state": "locked_by_other", "owner": lock.owner,
                        "message": f"Locked by {lock.owner}: your changes will conflict with theirs, and the server "
                                   f"will refuse your push until they unlock it"}
        elif lock is not None:
            files[p] = {"state": "locked_by_you", "owner": lock.owner,
                        "message": "You hold the lock: unlock it after pushing (git lfs unlock)"}
        elif p in lk:
            files[p] = {"state": "lockable", "owner": None,
                        "message": "Marked lockable but not locked: lock it before editing so nobody else changes it"}
        elif conflicted and p in conflicted and is_supported(p):
            files[p] = {"state": "suggest_lockable", "owner": None,
                        "message": "Edited on two branches at once: marking such files lockable "
                                   "(binarygit install --lockable) lets people take turns instead of merging"}
    d = st.to_dict()
    d["files"] = files
    d["others"] = [x.to_dict() for x in st.locks if x.mine is False]
    return d


def set_lock(repo: GitRepo, path: str, locked: bool, force: bool = False) -> dict:
    """``git lfs lock`` / ``unlock`` one file."""
    if not lfs_available(repo):
        raise BinaryGitError("git-lfs is not installed")
    args = ["lfs", "lock" if locked else "unlock", "--json", path] + (["--force"] if force and not locked else [])
    with _lock:
        _cache.pop(str(repo.root), None)
    try:
        raw = repo.run(*args)
        data = json.loads(raw.decode("utf-8"))
    except GitError as exc:
        raise BinaryGitError(str(exc).split(" failed: ", 1)[-1]) from exc
    except ValueError as exc:
        raise BinaryGitError("git lfs gave an answer that is not JSON") from exc
    if isinstance(data, dict) and data.get("message") and not data.get("id") and not data.get("unlocked"):
        raise BinaryGitError(data["message"])
    return data if isinstance(data, dict) else {"result": data}

"""Git integration layer (wraps the git CLI).

* Read operations never modify anything.
* Operations that change the working tree, index, or HEAD require
  ``confirm=True`` and raise ``ConfirmationRequiredError`` otherwise.
* Commit history is never rewritten by this tool.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from binarygit.core.errors import ConfirmationRequiredError, GitError

WORKTREE = "WORKTREE"
INDEX = "INDEX"
_LFS_HEADER = b"version https://git-lfs.github.com/spec/v1"


@dataclass
class FileStatus:
    path: str
    orig_path: str | None = None
    index: str = " "          # X of porcelain XY
    worktree: str = " "       # Y of porcelain XY
    conflicted: bool = False

    @property
    def staged(self) -> bool:
        return self.index not in (" ", "?", "!") and not self.conflicted

    @property
    def unstaged(self) -> bool:
        return self.worktree not in (" ",) and not self.conflicted

    @property
    def change(self) -> str:
        code = self.index if self.index not in (" ", "?") else self.worktree
        if self.conflicted:
            return "conflicted"
        return {"M": "modified", "A": "added", "D": "deleted", "R": "renamed", "C": "copied",
                "?": "untracked", "T": "typechange"}.get(code, "modified")

    def to_dict(self) -> dict:
        return {"path": self.path, "orig_path": self.orig_path, "index": self.index, "worktree": self.worktree,
                "staged": self.staged, "unstaged": self.unstaged, "conflicted": self.conflicted,
                "change": self.change}


@dataclass
class Commit:
    sha: str
    short: str
    author: str
    email: str
    date: str
    subject: str
    parents: list[str] = field(default_factory=list)
    path: str | None = None       # path of the file at this commit (follows renames)

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class ChangedFile:
    status: str
    path: str
    old_path: str | None = None

    def to_dict(self) -> dict:
        return self.__dict__.copy()


class GitRepo:
    def __init__(self, root: str | os.PathLike, git: str = "git"):
        self.root = Path(root).resolve()
        self.git = git

    # ---- plumbing -----------------------------------------------------
    @classmethod
    def discover(cls, path: str | os.PathLike, git: str = "git") -> "GitRepo":
        p = Path(path).resolve()
        if p.is_file():
            p = p.parent
        try:
            out = subprocess.run([git, "rev-parse", "--show-toplevel"], cwd=p, capture_output=True, check=False)
        except FileNotFoundError as exc:
            raise GitError(f"Git executable not found: {git}") from exc
        except NotADirectoryError as exc:
            raise GitError(f"Not a directory: {p}") from exc
        if out.returncode != 0:
            raise GitError(f"Not a Git repository: {p}", out.stderr.decode(errors="replace"), out.returncode)
        return cls(out.stdout.decode().strip(), git)

    def run(self, *args: str, input: bytes | None = None, check: bool = True, env: dict | None = None) -> bytes:
        cmd = [self.git, "-c", "core.quotepath=off", "-c", "color.ui=false", *args]
        e = dict(os.environ)
        e["GIT_TERMINAL_PROMPT"] = "0"
        e["LC_ALL"] = e.get("LC_ALL", "C")
        if env:
            e.update(env)
        try:
            res = subprocess.run(cmd, cwd=self.root, input=input, capture_output=True, env=e)
        except FileNotFoundError as exc:
            raise GitError(f"Git executable not found: {self.git}") from exc
        if check and res.returncode != 0:
            err = res.stderr.decode(errors="replace").strip()
            raise GitError(f"git {' '.join(args[:3])} failed: {err.splitlines()[-1] if err else res.returncode}",
                           err, res.returncode)
        return res.stdout

    def text(self, *args: str, check: bool = True) -> str:
        return self.run(*args, check=check).decode("utf-8", errors="replace")

    # ---- path safety -----------------------------------------------------
    def safe_path(self, rel: str) -> Path:
        """Resolve a repository-relative path, refusing anything that escapes
        the work tree (path traversal) or points into .git."""
        if not rel or "\x00" in rel:
            raise GitError(f"Invalid path {rel!r}")
        pp = PurePosixPath(rel.replace("\\", "/"))
        if pp.is_absolute() or ".." in pp.parts or (pp.parts and pp.parts[0].lower() == ".git") or ":" in pp.parts[0]:
            raise GitError(f"Unsafe path {rel!r}")
        full = (self.root / Path(*pp.parts)).resolve()
        if self.root != full and self.root not in full.parents:
            raise GitError(f"Path escapes repository: {rel!r}")
        return full

    # ---- info ---------------------------------------------------------
    @property
    def git_dir(self) -> Path:
        d = self.text("rev-parse", "--git-dir").strip()
        p = Path(d)
        return p if p.is_absolute() else (self.root / p).resolve()

    def current_branch(self) -> str | None:
        out = self.text("symbolic-ref", "--quiet", "--short", "HEAD", check=False).strip()
        return out or None

    def head(self) -> str | None:
        out = self.text("rev-parse", "--verify", "--quiet", "HEAD", check=False).strip()
        return out or None

    def branches(self) -> list[dict]:
        fmt = "%(refname:short)%09%(objectname:short)%09%(HEAD)%09%(upstream:short)%09%(committerdate:iso-strict)"
        out = []
        for ref_kind in ("refs/heads", "refs/remotes"):
            for line in self.text("for-each-ref", f"--format={fmt}", ref_kind).splitlines():
                parts = line.split("\t")
                if len(parts) < 5 or parts[0].endswith("/HEAD"):
                    continue
                out.append({"name": parts[0], "sha": parts[1], "current": parts[2] == "*",
                            "upstream": parts[3] or None, "date": parts[4], "remote": ref_kind == "refs/remotes"})
        return out

    def merge_in_progress(self) -> dict | None:
        gd = self.git_dir
        if (gd / "rebase-merge").exists() or (gd / "rebase-apply").exists():
            rh = gd / "REBASE_HEAD"
            commit = rh.read_text().strip() if rh.exists() else None
            return {"kind": "rebase", "heads": [commit] if commit else [], "commit": commit, "message": ""}
        mh = gd / "MERGE_HEAD"
        if mh.exists():
            heads = mh.read_text().split()
            msg = (gd / "MERGE_MSG").read_text(errors="replace") if (gd / "MERGE_MSG").exists() else ""
            return {"kind": "merge", "heads": heads, "message": msg.splitlines()[0] if msg else ""}
        for name, kind in (("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
            if (gd / name).exists():
                return {"kind": kind, "heads": [(gd / name).read_text().strip()], "message": ""}
        return None

    # ---- finishing an interrupted operation (explicit confirmation) -------------
    _OPS = {"merge": "merge", "rebase": "rebase", "cherry-pick": "cherry-pick", "revert": "revert"}

    def continue_operation(self, confirm: bool = False) -> str:
        """Finish the merge / rebase step / cherry-pick / revert after all
        conflicts are resolved and staged.  Creates a commit."""
        op = self.merge_in_progress()
        if op is None:
            raise GitError("No merge, rebase, cherry-pick or revert is in progress")
        if not confirm:
            raise ConfirmationRequiredError(f"Continuing the {op['kind']} creates a commit; confirmation required")
        if self.conflicts():
            raise GitError("Resolve and stage every conflicted file first")
        # core.editor=true: keep Git's prepared message instead of opening an editor
        if op["kind"] == "merge":
            out = self.text("-c", "core.editor=true", "commit", "--no-edit")
        else:
            out = self.text("-c", "core.editor=true", self._OPS[op["kind"]], "--continue")
        return out.strip()

    def abort_operation(self, confirm: bool = False) -> None:
        """Abort the merge / rebase / cherry-pick / revert, restoring the state
        before it started (discards conflict resolutions)."""
        op = self.merge_in_progress()
        if op is None:
            raise GitError("No merge, rebase, cherry-pick or revert is in progress")
        if not confirm:
            raise ConfirmationRequiredError(f"Aborting the {op['kind']} discards your conflict resolutions; "
                                            f"confirmation required")
        self.run(self._OPS[op["kind"]], "--abort")

    def status(self) -> list[FileStatus]:
        raw = self.run("status", "--porcelain=v1", "-z", "--untracked-files=all", "-M")
        items = raw.split(b"\x00")
        out: list[FileStatus] = []
        i = 0
        while i < len(items):
            entry = items[i].decode("utf-8", errors="replace")
            i += 1
            if len(entry) < 4:
                continue
            x, y, path = entry[0], entry[1], entry[3:]
            orig = None
            if x in "RC":
                orig = items[i].decode("utf-8", errors="replace")
                i += 1
            conflicted = (x + y) in ("DD", "AU", "UD", "UA", "DU", "AA", "UU")
            out.append(FileStatus(path, orig, x, y, conflicted))
        return out

    # ---- content access ---------------------------------------------------
    def read(self, rev: str, path: str) -> bytes | None:
        """Bytes of ``path`` at ``rev``; rev may be WORKTREE, INDEX, ':1'/':2'/':3'
        (merge stages) or any commit-ish.  None if the file does not exist."""
        if rev == WORKTREE:
            p = self.safe_path(path)
            return p.read_bytes() if p.is_file() else None
        self.safe_path(path)
        spec = f":{path}" if rev == INDEX else (f"{rev}:{path}" if not rev.startswith(":") else f"{rev}:{path}")
        res = subprocess.run([self.git, "cat-file", "blob", spec], cwd=self.root, capture_output=True)
        if res.returncode != 0:
            return None
        return self._smudge_lfs(res.stdout, path)

    def _smudge_lfs(self, data: bytes, path: str) -> bytes:
        from binarygit.git import lfs
        if lfs.is_pointer(data):
            try:
                return lfs.smudge(data, path, cwd=str(self.root))
            except GitError:
                return data      # object not available: callers see the pointer and report it
        return data

    def resolve_rev(self, rev: str) -> str:
        return self.text("rev-parse", "--verify", f"{rev}^{{commit}}").strip()

    def changed_files(self, a: str, b: str) -> list[ChangedFile]:
        """Files changed between two revisions; b may be WORKTREE or INDEX."""
        if b == WORKTREE:
            args = ["diff", "--name-status", "-z", "-M", a]
        elif b == INDEX:
            args = ["diff", "--name-status", "-z", "-M", "--cached", a]
        else:
            args = ["diff", "--name-status", "-z", "-M", a, b]
        items = self.run(*args).split(b"\x00")
        out = []
        i = 0
        while i < len(items):
            st = items[i].decode()
            i += 1
            if not st:
                continue
            if st[0] in "RC":
                old, new = items[i].decode("utf-8", "replace"), items[i + 1].decode("utf-8", "replace")
                i += 2
                out.append(ChangedFile(st[0], new, old))
            else:
                p = items[i].decode("utf-8", "replace")
                i += 1
                out.append(ChangedFile(st[0], p))
        if b == WORKTREE:
            for fs in self.status():
                if fs.index == "?":
                    out.append(ChangedFile("A", fs.path))
        return out

    def log(self, path: str | None = None, rev: str = "HEAD", limit: int = 100, follow: bool = True) -> list[Commit]:
        if self.head() is None:
            return []
        sep, end = "\x1f", "\x1e"
        fmt = end + sep.join(["%H", "%h", "%an", "%ae", "%aI", "%s", "%P"])   # record *prefix*
        args = ["log", f"--format={fmt}", f"-n{int(limit)}", rev]
        if path:
            self.safe_path(path)
            args = ["log", f"--format={fmt}", f"-n{int(limit)}", "--name-only"] + (["--follow"] if follow else []) + \
                   [rev, "--", path]
        out = self.text(*args)
        commits = []
        for chunk in out.split(end):
            chunk = chunk.strip("\n")
            if not chunk:
                continue
            head, _, files = chunk.partition("\n")
            f = head.split(sep)
            if len(f) < 7:
                continue
            fpath = None
            if path:
                names = [x for x in files.strip().splitlines() if x.strip()]
                fpath = names[0] if names else path
            commits.append(Commit(f[0], f[1], f[2], f[3], f[4], f[5], f[6].split(), fpath))
        return commits

    def conflicts(self) -> list[dict]:
        """Unmerged index entries: [{path, stages: {1: sha, 2: sha, 3: sha}}]."""
        raw = self.run("ls-files", "-u", "-z")
        by_path: dict[str, dict] = {}
        for entry in raw.split(b"\x00"):
            if not entry:
                continue
            meta, _, path = entry.decode("utf-8", "replace").partition("\t")
            mode, sha, stage = meta.split()
            by_path.setdefault(path, {"path": path, "stages": {}})["stages"][int(stage)] = sha
        return list(by_path.values())

    def stage_blob(self, path: str, stage: int) -> bytes | None:
        return self.read(f":{stage}", path)

    def attributes(self, path: str) -> dict[str, str]:
        out = self.text("check-attr", "diff", "merge", "--", path)
        res = {}
        for line in out.splitlines():
            parts = line.split(": ")
            if len(parts) == 3:
                res[parts[1]] = parts[2]
        return res

    # ---- mutating operations (explicit confirmation) ------------------------
    def stage(self, paths: list[str]) -> None:
        for p in paths:
            self.safe_path(p)
        self.run("add", "--", *paths)

    def unstage(self, paths: list[str]) -> None:
        for p in paths:
            self.safe_path(p)
        if self.head() is None:
            self.run("rm", "--cached", "--quiet", "--", *paths)
        else:
            self.run("restore", "--staged", "--", *paths)

    def restore(self, paths: list[str], source: str | None = None, confirm: bool = False) -> None:
        """Discard working-tree changes (destructive)."""
        if not confirm:
            raise ConfirmationRequiredError("Restoring files discards uncommitted changes; confirmation required")
        for p in paths:
            self.safe_path(p)
        args = ["restore", "--worktree"]
        if source:
            args += ["--source", source]
        self.run(*args, "--", *paths)

    def checkout(self, branch: str, confirm: bool = False) -> None:
        if not confirm:
            raise ConfirmationRequiredError("Switching branches changes the working tree; confirmation required")
        if branch.startswith("-"):
            raise GitError("Invalid branch name")
        self.run("switch", branch)

    def has_local_changes(self) -> bool:
        """Staged or unstaged changes to tracked files (untracked files ignored)."""
        return any(fs.index not in ("?", "!") for fs in self.status())

    def merge_branch(self, branch: str, confirm: bool = False) -> dict:
        """``git merge --no-edit <branch>`` into the current branch.  Refuses to
        start with uncommitted changes.  Returns {"ok", "conflicts", "output"}."""
        if not confirm:
            raise ConfirmationRequiredError("Merging creates a commit on the current branch; confirmation required")
        if branch.startswith("-"):
            raise GitError("Invalid branch name")
        if self.merge_in_progress():
            raise GitError("Another merge/rebase/cherry-pick is already in progress")
        if self.has_local_changes():
            raise GitError("Commit or stash your local changes before merging")
        res = subprocess.run([self.git, "-c", "core.editor=true", "merge", "--no-edit", branch], cwd=self.root,
                             capture_output=True)
        out = (res.stdout + res.stderr).decode(errors="replace").strip()
        conflicts = [c["path"] for c in self.conflicts()]
        if res.returncode != 0 and not conflicts:
            raise GitError(f"git merge failed: {out.splitlines()[-1] if out else res.returncode}", out, res.returncode)
        return {"ok": res.returncode == 0, "conflicts": conflicts, "output": out}

    def mark_resolved(self, path: str, confirm: bool = False) -> None:
        if not confirm:
            raise ConfirmationRequiredError("Marking a conflict resolved requires explicit confirmation")
        self.stage([path])

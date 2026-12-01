"""High-level repository operations combining Git and format plugins."""

from __future__ import annotations

import fnmatch
import posixpath

from binarygit.core.errors import BinaryGitError
from binarygit.core.model import FileDiff
from binarygit.core.registry import find_plugin, is_supported, plugins
from binarygit.git.repo import INDEX, WORKTREE, GitRepo
from binarygit.services import settings as settings_mod


def open_repo(path: str) -> GitRepo:
    s = settings_mod.load()
    repo = GitRepo.discover(path, s.git_path)
    settings_mod.remember_repo(str(repo.root))
    return repo


def ignored(path: str) -> bool:
    name = posixpath.basename(path)
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(path, p) for p in settings_mod.load().ignore_patterns)


def format_of(path: str) -> dict:
    p = find_plugin(path)
    return {"plugin": p.name, "label": p.label, "supported": p.name != "opaque", "merge": p.capabilities.merge}


def repo_summary(repo: GitRepo) -> dict:
    status = repo.status()
    binary = [fs for fs in status if is_supported(fs.path) and not ignored(fs.path)]
    head = repo.head()
    return {
        "root": str(repo.root),
        "branch": repo.current_branch(),
        "head": head,
        "detached": head is not None and repo.current_branch() is None,
        "merge": repo.merge_in_progress(),
        "changes": [dict(fs.to_dict(), **format_of(fs.path)) for fs in status if not ignored(fs.path)],
        "binary_changes": len(binary),
        "conflicts": [c["path"] for c in repo.conflicts()],
        "recent_binary_commits": recent_binary_commits(repo, limit=10),
    }


def recent_binary_commits(repo: GitRepo, limit: int = 10) -> list[dict]:
    if repo.head() is None:
        return []
    exts = sorted({e for p in plugins() for e in p.extensions})
    if not exts:
        return []
    out = repo.text("log", "-n", "200", "--format=\x1e%H\x1f%h\x1f%an\x1f%aI\x1f%s", "--name-status", "-M", "HEAD",
                    "--", *[f"*{e}" for e in exts], check=False)
    res = []
    for chunk in out.split("\x1e"):
        if not chunk.strip():
            continue
        head, _, files = chunk.partition("\n")
        f = head.split("\x1f")
        if len(f) < 5:
            continue
        for line in [x for x in files.splitlines() if x.strip()]:
            cols = line.split("\t")
            if len(cols) < 2:
                continue
            status = cols[0][:1]
            # renames/copies list the old and the new path; the diff needs both
            old_path, path = (cols[1], cols[2]) if status in "RC" and len(cols) >= 3 else (None, cols[1])
            res.append({"sha": f[0], "short": f[1], "author": f[2], "date": f[3], "subject": f[4], "path": path,
                        "old_path": old_path, "status": status})
            if len(res) >= limit:
                return res
    return res


def describe_rev(rev: str) -> str:
    return {"WORKTREE": "working tree", "INDEX": "staged (index)"}.get(rev, rev)


def diff_file(repo: GitRepo, path: str, old_rev: str = "HEAD", new_rev: str = WORKTREE,
              old_path: str | None = None, options: dict | None = None) -> FileDiff:
    opts = settings_mod.load().diff_options()
    opts.update(options or {})
    old = repo.read(old_rev, old_path or path) if old_rev else None
    new = repo.read(new_rev, path)
    if old is None and new is None:
        raise BinaryGitError(f"{path} does not exist in {describe_rev(old_rev)} or {describe_rev(new_rev)}")
    plugin = find_plugin(path, new if new is not None else old)
    fd = plugin.diff(old, new, path, describe_rev(old_rev), describe_rev(new_rev), opts)
    fd.view.setdefault("plugin", plugin.name)
    return fd


def compare_revisions(repo: GitRepo, a: str, b: str) -> list[dict]:
    out = []
    for cf in repo.changed_files(a, b):
        if ignored(cf.path):
            continue
        d = cf.to_dict()
        d.update(format_of(cf.path))
        out.append(d)
    return out


__all__ = ["open_repo", "repo_summary", "diff_file", "compare_revisions", "WORKTREE", "INDEX"]

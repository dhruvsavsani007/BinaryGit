"""Predict what merging a branch would do - without touching the repository.

For every file changed on both sides since the merge base, supported binary
files are merged in memory with the real three-way engine, so the user sees
"clean" vs "N conflicts" per workbook *before* starting the merge.
"""

from __future__ import annotations

from binarygit.core.errors import BinaryGitError
from binarygit.core.registry import find_plugin
from binarygit.git.repo import GitRepo


def merge_preview(repo: GitRepo, branch: str, max_files: int = 50) -> dict:
    head = repo.head()
    if head is None:
        raise BinaryGitError("The repository has no commits yet")
    theirs = repo.resolve_rev(branch)
    base = repo.text("merge-base", "HEAD", theirs, check=False).strip()
    if not base:
        raise BinaryGitError(f"'{branch}' has no common history with the current branch")
    if base == theirs:
        return {"branch": branch, "status": "up-to-date", "files": [], "fast_forward": False}
    fast_forward = base == head
    ours_changed = {cf.path: cf for cf in repo.changed_files(base, "HEAD")}
    theirs_changed = {cf.path: cf for cf in repo.changed_files(base, theirs)}
    files = []
    for path in sorted(set(ours_changed) | set(theirs_changed)):
        plugin = find_plugin(path)
        both = path in ours_changed and path in theirs_changed
        item = {"path": path, "format": plugin.label, "supported": plugin.name != "opaque",
                "changed_in": "both" if both else ("ours" if path in ours_changed else "theirs")}
        if not both:
            item["result"] = "taken from " + item["changed_in"] if item["changed_in"] == "theirs" else "unchanged"
            if item["changed_in"] == "theirs":
                files.append(item)
            continue
        if plugin.name == "opaque" or not plugin.capabilities.merge:
            item["result"] = "text merge by git" if plugin.name == "opaque" else "cannot be merged (choose a side)"
            files.append(item)
            continue
        if len([f for f in files if "conflicts" in f]) >= max_files:
            item["result"] = "not analysed (too many files)"
            files.append(item)
            continue
        b = repo.read(base, theirs_changed[path].old_path or path)
        o = repo.read("HEAD", path)
        t = repo.read(theirs, path)
        if o is None or t is None:
            item["result"] = "deleted on one side and changed on the other"
            item["conflicts"] = 1
            files.append(item)
            continue
        try:
            s = plugin.merge(b, o, t, path)
            item["conflicts"] = len(s.conflicts)
            item["auto_merged"] = len(s.notes)
            item["categories"] = s.to_dict()["categories"]
            item["result"] = "clean" if not s.conflicts else f"{len(s.conflicts)} conflict(s)"
        except BinaryGitError as exc:
            item["result"] = f"cannot be merged automatically: {exc}"
            item["conflicts"] = 1
        files.append(item)
    total = sum(f.get("conflicts", 0) for f in files)
    return {"branch": branch, "status": "conflicts" if total else "clean", "fast_forward": fast_forward,
            "conflicts": total, "files": files, "base": base, "theirs": theirs}

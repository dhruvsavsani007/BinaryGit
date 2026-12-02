"""Phase 11: YAML and TOML (#14)."""

import pytest

from binarygit.core.registry import find_plugin

pytest.importorskip("ruamel.yaml")
pytest.importorskip("tomlkit")

YAML_BASE = b"""# service settings
name: web   # the service
replicas: 2
env:
    - KEY=1
    - OTHER=2
ports:
  - 80
  - 443
"""


def merge(name, b, o, t):
    p = find_plugin(name, o)
    s = p.merge(b, o, t, name)
    return p, s


def ok(s) -> bytes:
    assert not s.conflicts, [c.description for c in s.conflicts]
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    return out


def test_yaml_merge_keeps_comments_and_untouched_lines():
    ours = YAML_BASE.replace(b"replicas: 2", b"replicas: 3")
    theirs = YAML_BASE.replace(b"  - 443\n", b"  - 443\n  - 8080\n").replace(b"name: web ", b"name: api ")
    p, s = merge("svc.yaml", YAML_BASE, ours, theirs)
    assert p.name == "yaml"
    out = ok(s)
    assert out == (b"# service settings\nname: api   # the service\nreplicas: 3\nenv:\n    - KEY=1\n    - OTHER=2\n"
                   b"ports:\n  - 80\n  - 443\n  - 8080\n")


def test_yaml_same_value_changed_on_both_branches_conflicts():
    _, s = merge("svc.yml", YAML_BASE, YAML_BASE.replace(b"replicas: 2", b"replicas: 3"),
                 YAML_BASE.replace(b"replicas: 2", b"replicas: 5"))
    assert [c.ref for c in s.conflicts] == ["$.replicas"]
    s.resolve(s.conflicts[0].id, "theirs")
    assert b"replicas: 5" in s.build_output()


def test_yaml_multi_document_and_crlf():
    base = b"a: 1\r\nb: 2\r\n---\r\nc: 3\r\n"
    ours = b"a: 10\r\nb: 2\r\n---\r\nc: 3\r\n"
    theirs = b"a: 1\r\nb: 2\r\n---\r\nc: 30\r\n"
    out = ok(merge("x.yaml", base, ours, theirs)[1])
    assert out == b"a: 10\r\nb: 2\r\n---\r\nc: 30\r\n"


TOML_BASE = b"""# project
[project]
name = "app"   # do not rename
version = "1.0"
dependencies = ["a", "b"]

[tool.ruff]
line-length = 100
"""


def test_toml_merge_tables_keys_and_arrays():
    ours = TOML_BASE.replace(b'version = "1.0"', b'version = "1.1"')
    theirs = TOML_BASE.replace(b'["a", "b"]', b'["a", "b", "c"]') + b"\n[tool.pytest]\naddopts = \"-q\"\n"
    p, s = merge("pyproject.toml", TOML_BASE, ours, theirs)
    assert p.name == "toml"
    out = ok(s)
    text = out.decode()
    assert 'version = "1.1"' in text and '"c"' in text and "[tool.pytest]" in text
    assert 'name = "app"   # do not rename' in text and text.startswith("# project\n")


def test_toml_conflict_and_invalid_file():
    _, s = merge("a.toml", TOML_BASE, TOML_BASE.replace(b"100", b"110"), TOML_BASE.replace(b"100", b"120"))
    assert [c.ref for c in s.conflicts] == ['$.tool.ruff["line-length"]']
    from binarygit.services.lint import lint_data
    assert [f.rule for f in lint_data(b"[a\nb = 1\n", "a.toml")] == ["invalid"]
    assert [f.rule for f in lint_data(b"a: [1\n", "a.yaml")] == ["invalid"]


def test_yaml_and_toml_diff_locates_changes():
    p = find_plugin("svc.yaml")
    fd = p.diff(YAML_BASE, YAML_BASE.replace(b"replicas: 2", b"replicas: 4"), "svc.yaml")
    c = fd.changes[0]
    assert c.detail["path"] == "$.replicas" and c.detail["line_new"] == 3
    t = find_plugin("a.toml")
    fd = t.diff(TOML_BASE, TOML_BASE.replace(b"100", b"99"), "a.toml")
    assert fd.changes[0].detail["line_new"] == 8


def test_yaml_merge_through_git(repo):
    from binarygit.git.install import install
    install("local", str(repo.path), formats=["yaml"])
    assert "*.yaml merge=binarygit" in (repo.path / ".gitattributes").read_text()
    repo.write("svc.yaml", YAML_BASE)
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "f")
    repo.write("svc.yaml", YAML_BASE.replace(b"  - 80\n", b"  - 80\n  - 81\n"))
    repo.commit("f")
    repo.git("checkout", "-q", "main")
    repo.write("svc.yaml", YAML_BASE.replace(b"    - OTHER=2\n", b"    - OTHER=2\n    - THIRD=3\n"))
    repo.commit("m")
    res = repo.git("merge", "-q", "f", "-m", "merge", check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    assert b"    - THIRD=3\n" in repo.read("svc.yaml") and b"  - 81\n" in repo.read("svc.yaml")

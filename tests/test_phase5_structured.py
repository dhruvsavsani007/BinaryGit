"""Phase 5 (#20): JSON and XML structural diff / three-way merge."""

import json

import pytest

from binarygit.core.errors import UnsafeArchiveError
from binarygit.core.registry import find_plugin
from binarygit.core.xmltree import parse
from binarygit.formats.json_plugin import JsonPlugin
from binarygit.formats.xml_plugin import XmlPlugin

J = JsonPlugin()
X = XmlPlugin()


def jmerge(base, ours, theirs, path="a.json"):
    def enc(v):
        return v if isinstance(v, bytes) else json.dumps(v, indent=2).encode() + b"\n"
    return J.merge(enc(base) if base is not None else None, enc(ours), enc(theirs), path)


# ---------------------------------------------------------------- JSON -----

def test_plugins_are_registered_by_extension():
    assert find_plugin("package.json").name == "json"
    assert find_plugin("nb.ipynb").name == "json"
    assert find_plugin("App.csproj").name == "xml"
    assert find_plugin("icon.svg").name == "xml"


def test_json_keys_added_on_both_branches_merge_cleanly():
    base = {"name": "app", "deps": {"a": "1"}}
    s = jmerge(base, {"name": "app", "deps": {"a": "1", "b": "2"}}, {"name": "app2", "deps": {"a": "1", "c": "3"}})
    assert not s.conflicts
    out = json.loads(s.build_output())
    assert out == {"name": "app2", "deps": {"a": "1", "b": "2", "c": "3"}}
    assert s.validate(s.build_output()).ok


def test_json_same_key_changed_differently_is_a_conflict_with_manual_option():
    s = jmerge({"v": 1, "x": {"y": "a"}}, {"v": 2, "x": {"y": "a"}}, {"v": 3, "x": {"y": "b"}})
    assert len(s.conflicts) == 1
    c = s.conflicts[0]
    assert c.ref == "$.v" and (c.base, c.ours, c.theirs) == (1, 2, 3)
    assert "manual" in c.options
    s.resolve(c.id, "manual", '{"n": 4}')
    assert json.loads(s.build_output()) == {"v": {"n": 4}, "x": {"y": "b"}}
    s.resolve(c.id, "manual", "plain words")
    assert json.loads(s.build_output())["v"] == "plain words"


def test_json_removed_vs_modified_conflict():
    s = jmerge({"a": 1, "b": 2}, {"b": 2}, {"a": 5, "b": 2})
    assert len(s.conflicts) == 1 and s.conflicts[0].ours == "(removed)"
    s.resolve(s.conflicts[0].id, "ours")
    assert json.loads(s.build_output()) == {"b": 2}
    s.resolve(s.conflicts[0].id, "theirs")
    assert json.loads(s.build_output()) == {"a": 5, "b": 2}


def test_json_arrays_of_objects_align_by_id():
    base = [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}, {"id": 3, "v": "c"}]
    ours = [{"id": 1, "v": "A"}, {"id": 2, "v": "b"}, {"id": 3, "v": "c"}, {"id": 4, "v": "d"}]
    theirs = [{"id": 1, "v": "a"}, {"id": 2, "v": "b", "w": True}, {"id": 3, "v": "c"}, {"id": 5, "v": "e"}]
    s = jmerge(base, ours, theirs)
    assert not s.conflicts, [c.description for c in s.conflicts]
    out = json.loads(s.build_output())
    assert [x["id"] for x in out] == [1, 2, 3, 4, 5]
    assert out[0]["v"] == "A" and out[1].get("w") is True


def test_json_different_inserts_at_same_place_offer_both():
    s = J.merge(b"[1, 2, 3]", b"[1, 2, 9, 3]", b"[1, 2, 8, 3]", "a.json")
    assert len(s.conflicts) == 1
    assert {"both", "both_theirs_first"} <= set(s.conflicts[0].options)
    s.resolve(s.conflicts[0].id, "both_theirs_first")
    assert json.loads(s.build_output()) == [1, 2, 8, 9, 3]
    s.resolve(s.conflicts[0].id, "both")
    assert json.loads(s.build_output()) == [1, 2, 9, 8, 3]


@pytest.mark.parametrize("text", [
    '{\n    "a": 1,\n    "list": [1, 2],\n    "o": {"k": "v"},\n    "n": 1.50\n}\n',
    '{\n\t"a": 1,\n\t"b": [\n\t\t1\n\t]\n}',
    '{"a":1,"b":[1,2],"n":1.0e3}',
    '{"a": 1, "b": [1, 2]}',
    '﻿{\r\n  "a": 1,\r\n  "u": "café"\r\n}\r\n',
    '{\n  "u": "caf\\u00e9",\n  "a": 1\n}\n',
])
def test_json_layout_is_preserved(text):
    from binarygit.formats.json_plugin import dump_json, parse_json
    data = text.encode("utf-8")
    val, lay = parse_json(data)
    assert dump_json(val, lay) == data          # the writer reproduces the file exactly
    ours = data.replace(b'"a": 1', b'"a": 2').replace(b'"a":1', b'"a":2')
    assert J.merge(data, ours, data, "a.json").build_output() == ours

def test_json_diff_lists_paths_and_view_rows():
    d = J.diff(b'{"a": 1, "b": [1, 2], "c": {"d": true}}', b'{"a": 2, "b": [1, 2, 3], "c": {}}', "x.json")
    descs = sorted(c.ref for c in d.changes)
    assert descs == ["$.a", "$.b[2]", "$.c.d"]
    assert d.view["kind"] == "document"
    rows = d.view["sections"][0]["rows"]
    assert all("row" in c.detail for c in d.changes)
    assert any(r["s"] == "modified" for r in rows)


def test_json_without_base_merges_as_additions():
    s = J.merge(None, b'{"a": 1}', b'{"b": 2}', "a.json")
    assert not s.conflicts and json.loads(s.build_output()) == {"a": 1, "b": 2}
    assert s.warnings


# ---------------------------------------------------------------- XML ------

CSPROJ = b"""<?xml version="1.0" encoding="utf-8"?>
<!-- project file -->
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFramework>net8.0</TargetFramework>
    <Version>1.0.0</Version>
  </PropertyGroup>
  <ItemGroup>
    <PackageReference Include="A" Version="1.0" />
    <PackageReference Include="B" Version="2.0" />
  </ItemGroup>
</Project>
"""


def test_xml_distinct_items_from_both_branches_are_combined():
    ours = CSPROJ.replace(b'"B" Version="2.0" />', b'"B" Version="2.0" />\n    <PackageReference Include="C" Version="3.0" />')
    theirs = CSPROJ.replace(b'"B" Version="2.0" />', b'"B" Version="2.0" />\n    <PackageReference Include="D" Version="4.0" />')
    theirs = theirs.replace(b"1.0.0", b"1.1.0")
    s = X.merge(CSPROJ, ours, theirs, "App.csproj")
    assert not s.conflicts
    out = s.build_output()
    assert s.validate(out).ok
    expected = theirs.replace(b'"B" Version="2.0" />', b'"B" Version="2.0" />\n    <PackageReference Include="C" Version="3.0" />')
    assert out == expected          # byte-exact: prolog, comment, " />" style and indentation kept


def test_xml_attribute_and_text_conflicts():
    ours = CSPROJ.replace(b'"A" Version="1.0"', b'"A" Version="1.1"').replace(b"1.0.0", b"2.0.0")
    theirs = CSPROJ.replace(b'"A" Version="1.0"', b'"A" Version="1.2"').replace(b"1.0.0", b"3.0.0")
    s = X.merge(CSPROJ, ours, theirs, "App.csproj")
    cats = sorted(c.category for c in s.conflicts)
    assert cats == ["attribute", "text"]
    attr = next(c for c in s.conflicts if c.category == "attribute")
    assert attr.ref.endswith("PackageReference[@Include=A]/@Version")
    s.resolve(attr.id, "manual", "1.3")
    txt = next(c for c in s.conflicts if c.category == "text")
    s.resolve(txt.id, "theirs")
    out = s.build_output()
    assert b'Version="1.3"' in out and b"<Version>3.0.0</Version>" in out
    assert s.validate(out).ok


def test_xml_namespaces_and_ignorable_prefixes_are_kept():
    base = (b'<w:document xmlns:w="urn:w" xmlns:w14="urn:w14" xmlns:mc="urn:mc" mc:Ignorable="w14">'
            b'<w:body><w:p w14:paraId="1"><w:t>a</w:t></w:p><w:p><w:t>b</w:t></w:p></w:body></w:document>')
    ours = base.replace(b"<w:t>a</w:t>", b"<w:t>A</w:t>")
    theirs = base.replace(b"<w:t>b</w:t>", b"<w:t>B</w:t>")
    s = X.merge(base, ours, theirs, "doc.xml")
    out = s.build_output()
    assert not s.conflicts
    assert out == base.replace(b"<w:t>a</w:t>", b"<w:t>A</w:t>").replace(b"<w:t>b</w:t>", b"<w:t>B</w:t>")


def test_xml_with_internal_dtd_is_refused():
    with pytest.raises(UnsafeArchiveError):
        parse(b'<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>')


def test_xml_external_doctype_is_kept():
    doc = (b'<?xml version="1.0"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
           b'"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist><dict><key>a</key><string>1</string></dict></plist>\n')
    ours = doc.replace(b"<string>1</string>", b"<string>2</string>")
    theirs = doc.replace(b"</dict>", b"<key>b</key><string>x</string></dict>")
    s = X.merge(doc, ours, theirs, "Info.plist")
    out = s.build_output()
    assert out.startswith(doc[:doc.index(b"<plist>")])
    assert b"<string>2</string>" in out and b"<key>b</key>" in out


def test_xml_diff_has_paths_and_rows():
    new = CSPROJ.replace(b"1.0.0", b"1.1.0").replace(b'<PackageReference Include="B" Version="2.0" />\n', b"")
    d = X.diff(CSPROJ, new, "App.csproj")
    kinds = sorted(c.kind for c in d.changes)
    assert kinds == ["element_removed", "text_changed"]
    assert all("row" in c.detail for c in d.changes)
    assert X.textconv(CSPROJ).startswith("<Project")


# ------------------------------------------------------------ git driver ----

def test_git_merge_of_json_uses_structural_merge(repo):
    repo.install_driver()
    (repo.path / ".gitattributes").write_text("*.json merge=binarygit\n", encoding="utf-8")
    repo.write("cfg.json", b'{\n  "a": 1,\n  "b": 2\n}\n')
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.write("cfg.json", b'{\n  "a": 1,\n  "b": 2,\n  "c": 3\n}\n')
    repo.commit("feature adds c")
    repo.git("checkout", "-q", "main")
    repo.write("cfg.json", b'{\n  "a": 1,\n  "b": 2,\n  "d": 4\n}\n')
    repo.commit("main adds d")
    # plain git conflicts here (both append after "b": 2); the driver merges
    res = repo.git("merge", "-q", "feature", "-m", "merge", check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads(repo.read("cfg.json")) == {"a": 1, "b": 2, "d": 4, "c": 3}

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


# ---------------------------------------------------------------- #15 OpenDocument

ODT_MT = "application/vnd.oasis.opendocument.text"
NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
      'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
      'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
      'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
      'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" '
      'xmlns:officeooo="http://openoffice.org/2009/office"')


def odt(paras, bold_name="T1", italic_name="T2", rsid="00001", pictures=None) -> bytes:
    """A minimal .odt.  ``paras``: list of paragraph strings; '*word*' is bold.
    The automatic style names (and rsids) are parameters: LibreOffice changes
    them on every save."""
    from binarygit.formats.odf import write_odf
    body = "".join(
        "<text:p text:style-name=\"Standard\">" + p.replace("*", "", 1).replace(
            "*", "", 1) + "</text:p>" if "*" not in p else
        "<text:p text:style-name=\"Standard\">" + p.split("*")[0] + f'<text:span text:style-name="{bold_name}">'
        + p.split("*")[1] + "</text:span>" + p.split("*")[2] + "</text:p>" for p in paras)
    content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {NS} office:version="1.3">'
               f'<office:automatic-styles>'
               f'<style:style style:name="{italic_name}" style:family="text"><style:text-properties fo:font-style="italic" officeooo:rsid="{rsid}"/></style:style>'
               f'<style:style style:name="{bold_name}" style:family="text"><style:text-properties fo:font-weight="bold" officeooo:rsid="{rsid}"/></style:style>'
               f'</office:automatic-styles><office:body><office:text>{body}</office:text></office:body>'
               f'</office:document-content>').encode()
    styles = f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles {NS}><office:styles/></office:document-styles>'.encode()
    parts = {"content.xml": content, "styles.xml": styles}
    for name, data in (pictures or {}).items():
        parts[name] = data
    man = ('<?xml version="1.0" encoding="UTF-8"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3">'
           f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{ODT_MT}"/>'
           '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
           '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
           + "".join(f'<manifest:file-entry manifest:full-path="{n}" manifest:media-type="image/png"/>' for n in (pictures or {}))
           + '</manifest:manifest>')
    parts["META-INF/manifest.xml"] = man.encode()
    return write_odf(ODT_MT, parts, list(parts))


PARAS = ["First paragraph about the plan.", "Second *bold* paragraph here.", "Third paragraph closes it."]


def test_odf_renumbered_automatic_styles_are_not_changes():
    p = find_plugin("a.odt")
    a = odt(PARAS)
    b = odt(PARAS, bold_name="T7", italic_name="T3", rsid="0009f")       # what a re-save does
    assert p.name == "odf"
    assert p.diff(a, b, "a.odt").identical
    s = p.merge(a, b, odt(PARAS, bold_name="T2", italic_name="T1"), "a.odt")
    assert not s.conflicts


def test_odf_paragraph_edits_merge_and_same_paragraph_conflicts():
    import io
    import zipfile
    p = find_plugin("a.odt")
    base = odt(PARAS)
    ours = odt(["First paragraph about the new plan."] + PARAS[1:], bold_name="T5")
    theirs = odt(PARAS[:2] + ["Third paragraph closes it.", "A fourth one."], bold_name="T9", rsid="00777")
    out = ok(p.merge(base, ours, theirs, "a.odt"))
    text = p.textconv(out, "a.odt")
    assert "the new plan" in text and "A fourth one." in text and "bold" in text
    z = zipfile.ZipFile(io.BytesIO(out))
    first = z.infolist()[0]
    assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
    s = p.merge(base, odt(["First X."] + PARAS[1:]), odt(["First Y."] + PARAS[1:]), "a.odt")
    assert len(s.conflicts) == 1 and s.conflicts[0].category == "paragraph"
    s.resolve(s.conflicts[0].id, "manual", "First Z.")
    assert "First Z." in p.textconv(ok_or_resolved(s), "a.odt")


def ok_or_resolved(s) -> bytes:
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    return out


def test_odf_pictures_added_on_both_branches_and_manifest():
    p = find_plugin("a.odt")
    base = odt(PARAS)
    ours = odt(PARAS, pictures={"Pictures/aaa.png": b"\x89PNG-ours"})
    theirs = odt(PARAS, pictures={"Pictures/bbb.png": b"\x89PNG-theirs"})
    out = ok(p.merge(base, ours, theirs, "a.odt"))
    from binarygit.formats.odf import OdfPackage
    od = OdfPackage(out)
    assert od.parts["Pictures/aaa.png"] == b"\x89PNG-ours" and od.parts["Pictures/bbb.png"] == b"\x89PNG-theirs"
    man = od.parts["META-INF/manifest.xml"].decode()
    assert "Pictures/aaa.png" in man and "Pictures/bbb.png" in man
    s = p.merge(base, odt(PARAS, pictures={"Pictures/x.png": b"1"}), odt(PARAS, pictures={"Pictures/x.png": b"2"}), "a.odt")
    assert [c.category for c in s.conflicts] == ["file"]


# ---------------------------------------------------------------- #16 Parquet row-level merge

def _pq(cols: dict, compression="zstd", meta=None) -> bytes:
    import io as _io

    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    t = pa.table(cols)
    if meta:
        t = t.replace_schema_metadata(meta)
    b = _io.BytesIO()
    pq.write_table(t, b, compression=compression, row_group_size=2)
    return b.getvalue()


def _rows(data: bytes) -> list[dict]:
    import io as _io

    import pyarrow.parquet as pq
    return pq.read_table(_io.BytesIO(data)).to_pylist()


def test_parquet_rows_and_cells_merge_and_keep_file_settings():
    import io as _io

    import pyarrow.parquet as pq
    base = _pq({"id": [1, 2, 3], "name": ["a", "b", "c"], "qty": [10, 20, 30]}, meta={"origin": "test"})
    ours = _pq({"id": [1, 2, 3, 4], "name": ["A", "b", "c", "d"], "qty": [10, 20, 30, 40]}, meta={"origin": "test"})
    theirs = _pq({"id": [1, 3], "name": ["a", "c"], "qty": [11, 30]}, meta={"origin": "test"})   # row 2 deleted
    s = find_plugin("x.parquet", base).merge(base, ours, theirs, "x.parquet")
    out = ok(s)
    assert _rows(out) == [{"id": 1, "name": "A", "qty": 11}, {"id": 3, "name": "c", "qty": 30},
                          {"id": 4, "name": "d", "qty": 40}]
    f = pq.ParquetFile(_io.BytesIO(out))
    assert f.metadata.row_group(0).column(0).compression == "ZSTD" and f.metadata.row_group(0).num_rows == 2
    assert f.schema_arrow.metadata[b"origin"] == b"test"


def test_parquet_conflicts_and_schema_change_on_one_side():
    base = _pq({"id": [1, 2], "v": ["x", "y"]})
    s = find_plugin("x.parquet", base).merge(base, _pq({"id": [1, 2], "v": ["X", "y"]}),
                                             _pq({"id": [1, 2], "v": ["Z", "y"]}), "x.parquet")
    assert [(c.category, c.ref) for c in s.conflicts] == [("cell_value", "id=1, v")]
    s.resolve(s.conflicts[0].id, "theirs")
    assert _rows(s.build_output())[0]["v"] == "Z"
    # theirs adds a column, ours edits a row: both survive
    s = find_plugin("x.parquet", base).merge(base, _pq({"id": [1, 2], "v": ["x", "Y"]}),
                                             _pq({"id": [1, 2], "v": ["x", "y"], "w": [5, 6]}), "x.parquet")
    assert _rows(ok(s)) == [{"id": 1, "v": "x", "w": 5}, {"id": 2, "v": "Y", "w": 6}]


def test_parquet_without_key_column_matches_rows_by_content():
    # (Phase 13: was a whole-file choice) one-column rows: an edit is a removal plus an addition
    base = _pq({"v": ["x", "y"]})
    s = find_plugin("x.parquet", base).merge(base, _pq({"v": ["x", "z"]}), _pq({"v": ["q", "y"]}), "x.parquet")
    assert not s.conflicts
    assert sorted(r["v"] for r in _rows(s.build_output())) == ["q", "z"]


# ---------------------------------------------------------------- #17 image diff

def _img(size=(40, 30), color=(0, 0, 255), dot=None, fmt="PNG") -> bytes:
    import io as _io

    from PIL import Image
    im = Image.new("RGB", size, color)
    if dot:
        x, y, w, h = dot
        for i in range(x, x + w):
            for j in range(y, y + h):
                im.putpixel((i, j), (255, 255, 0))
    b = _io.BytesIO()
    im.save(b, fmt)
    return b.getvalue()


def test_image_diff_counts_and_locates_changed_pixels():
    pytest.importorskip("PIL")
    p = find_plugin("logo.png")
    assert p.name == "image"
    fd = p.diff(_img(), _img(dot=(10, 5, 4, 3)), "logo.png")
    [c] = fd.changes
    assert c.kind == "pixels_changed" and c.new == 12 and c.detail["box"] == [10, 5, 14, 8]
    assert fd.view["kind"] == "image" and fd.view["highlight"].startswith("data:image/png;base64,")
    assert p.diff(_img(), _img(), "logo.png").identical


def test_image_resize_format_and_merge():
    pytest.importorskip("PIL")
    p = find_plugin("a.png")
    kinds = sorted(c.kind for c in p.diff(_img(), _img(size=(80, 60)), "a.png").changes)
    assert kinds == ["image_resized"]
    kinds = sorted(c.kind for c in p.diff(_img(), _img(fmt="GIF"), "a.png").changes)
    assert "image_format" in kinds
    base = _img()
    s = p.merge(base, _img(dot=(1, 1, 1, 1)), _img(dot=(2, 2, 1, 1)), "a.png")
    assert len(s.conflicts) == 1 and "choose the version" in s.conflicts[0].description
    s = p.merge(base, base, _img(dot=(2, 2, 1, 1)), "a.png")
    assert not s.conflicts and s.build_output() == _img(dot=(2, 2, 1, 1))
    assert "PNG 40x30" in p.textconv(base)
    assert find_plugin("data.bin", b"BM" + b"\x00" * 50).name == "opaque"     # no weak signature matches


def test_odt_merge_through_git(repo):
    from binarygit.git.install import install
    install("local", str(repo.path), formats=["odf"])
    repo.write("notes.odt", odt(PARAS))
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "f")
    repo.write("notes.odt", odt(PARAS + ["Added on the branch."], bold_name="T8"))
    repo.commit("f")
    repo.git("checkout", "-q", "main")
    repo.write("notes.odt", odt(["First paragraph about the plan, revised."] + PARAS[1:], bold_name="T4"))
    repo.commit("m")
    res = repo.git("merge", "-q", "f", "-m", "merge", check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    text = find_plugin("notes.odt").textconv(repo.read("notes.odt"))
    assert "revised" in text and "Added on the branch." in text
    assert "Added on the branch" in repo.git("diff", "HEAD~1", "--", "notes.odt").stdout     # textconv diff

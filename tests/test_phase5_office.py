"""Phase 5 (#19): Word and PowerPoint diff / three-way merge."""

import io

import pytest

from binarygit.core.opc import Package
from binarygit.core.registry import find_plugin

docx = pytest.importorskip("docx")
pptx = pytest.importorskip("pptx")
from pptx.util import Inches  # noqa: E402

W = find_plugin("a.docx")
P = find_plugin("a.pptx")


def make_doc(paras, table=None, image=None):
    d = docx.Document()
    for p in paras:
        if isinstance(p, tuple):
            d.add_heading(p[0], 1)
        else:
            d.add_paragraph(p)
    if table:
        t = d.add_table(rows=len(table), cols=len(table[0]))
        for i, r in enumerate(table):
            for j, v in enumerate(r):
                t.cell(i, j).text = v
    if image:
        d.add_picture(io.BytesIO(image))
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def edit_doc(data, fn):
    d = docx.Document(io.BytesIO(data))
    fn(d)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def texts(data):
    d = docx.Document(io.BytesIO(data))
    return [p.text for p in d.paragraphs], [[c.text for c in r.cells] for t in d.tables for r in t.rows]


PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0000003010100c9fe92ef0000000049454e44ae426082")
PNG2 = PNG[:-20] + bytes(reversed(PNG[-20:-12])) + PNG[-12:]


def test_plugins_registered():
    assert W.name == "word" and P.name == "powerpoint"
    assert find_plugin("t.dotx").name == "word"


def test_word_edits_to_different_paragraphs_merge():
    base = make_doc([("Intro",), "Alpha.", "Beta.", "Gamma."], [["a", "b"], ["c", "d"]])
    ours = edit_doc(base, lambda d: (setattr(d.paragraphs[1], "text", "Alpha EDITED."), d.add_paragraph("Ours added.")))
    theirs = edit_doc(base, lambda d: (setattr(d.paragraphs[0], "text", "Introduction"),
                                       setattr(d.paragraphs[3], "text", "Gamma CHANGED."),
                                       setattr(d.tables[0].cell(0, 1), "text", "B!")))
    s = W.merge(base, ours, theirs, "a.docx")
    assert not s.conflicts, [c.description for c in s.conflicts]
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    paras, cells = texts(out)
    assert paras == ["Introduction", "Alpha EDITED.", "Beta.", "Gamma CHANGED.", "Ours added."]
    assert cells == [["a", "B!"], ["c", "d"]]


def test_word_same_paragraph_conflict_supports_manual_text():
    base = make_doc(["One.", "Two.", "Three."])
    ours = edit_doc(base, lambda d: setattr(d.paragraphs[1], "text", "Two (ours)."))
    theirs = edit_doc(base, lambda d: setattr(d.paragraphs[1], "text", "Two (theirs)."))
    s = W.merge(base, ours, theirs, "a.docx")
    assert len(s.conflicts) == 1
    c = s.conflicts[0]
    assert c.category == "paragraph"
    assert (c.base, c.ours, c.theirs) == ("Two.", "Two (ours).", "Two (theirs).")
    assert "manual" in c.options and "“Two (ours).”" in c.ref
    s.resolve(c.id, "manual", "Two (agreed).\nSecond line")
    out = s.build_output()
    assert s.validate(out).ok
    assert texts(out)[0][1] == "Two (agreed).\nSecond line"
    s.resolve(c.id, "theirs")
    assert texts(s.build_output())[0][1] == "Two (theirs)."


def test_word_images_added_on_both_branches_are_kept():
    base = make_doc(["Text."])
    ours = edit_doc(base, lambda d: d.add_picture(io.BytesIO(PNG)))
    theirs = edit_doc(base, lambda d: (d.add_paragraph("Theirs para."), d.add_picture(io.BytesIO(PNG2))))
    s = W.merge(base, ours, theirs, "a.docx")
    # both appended at the end of the body: identical position -> keep both is offered
    if s.conflicts:
        s.resolve(s.conflicts[0].id, "both")
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    pkg = Package.from_bytes(out)
    media = sorted(n for n in pkg.parts if n.startswith("word/media/"))
    assert len(media) == 2 and {pkg.parts[m] for m in media} == {PNG, PNG2}
    d = docx.Document(io.BytesIO(out))
    assert len(d.inline_shapes) == 2


def test_word_diff_reports_paragraphs_and_formatting():
    base = make_doc(["Keep.", "Change me.", "Remove me."])

    def fn(d):
        d.paragraphs[1].text = "Changed you."
        d.paragraphs[2]._element.getparent().remove(d.paragraphs[2]._element)
        d.paragraphs[0].runs[0].bold = True
    new = edit_doc(base, fn)
    fd = W.diff(base, new, "a.docx")
    kinds = sorted(c.kind for c in fd.changes)
    assert kinds == ["paragraph_changed", "paragraph_deleted", "paragraph_formatting"]
    assert fd.view["kind"] == "document"
    sec = fd.view["sections"][0]
    assert sec["name"] == "Document body"
    assert all(c.detail.get("row") is not None for c in fd.changes)
    assert "Changed you." in W.textconv(new)


def deck(slides):
    p = pptx.Presentation()
    for title, body in slides:
        s = p.slides.add_slide(p.slide_layouts[1])
        s.shapes.title.text = title
        s.placeholders[1].text = body
    b = io.BytesIO()
    p.save(b)
    return b.getvalue()


def edit_deck(data, fn):
    p = pptx.Presentation(io.BytesIO(data))
    fn(p)
    b = io.BytesIO()
    p.save(b)
    return b.getvalue()


def slides_of(data):
    p = pptx.Presentation(io.BytesIO(data))
    return [(s.slide_id, [sh.text_frame.text for sh in s.shapes if sh.has_text_frame]) for s in p.slides]


def test_pptx_slides_added_on_both_branches_get_distinct_ids():
    base = deck([("One", "a"), ("Two", "b")])

    def o(p):
        p.slides[0].shapes.title.text = "One (ours)"
        p.slides.add_slide(p.slide_layouts[1]).shapes.title.text = "Ours new"

    def t(p):
        p.slides[1].placeholders[1].text = "b (theirs)"
        p.slides.add_slide(p.slide_layouts[1]).shapes.title.text = "Theirs new"
    s = P.merge(base, edit_deck(base, o), edit_deck(base, t), "d.pptx")
    assert not s.conflicts
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    got = slides_of(out)
    assert [x[1][0] for x in got] == ["One (ours)", "Two", "Ours new", "Theirs new"]
    assert got[1][1][1] == "b (theirs)"
    assert len({x[0] for x in got}) == 4


def test_pptx_shapes_added_to_the_same_slide_are_renumbered():
    base = deck([("One", "a")])
    o = edit_deck(base, lambda p: setattr(p.slides[0].shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1)).text_frame, "text", "ours box"))
    t = edit_deck(base, lambda p: setattr(p.slides[0].shapes.add_textbox(Inches(3), Inches(3), Inches(2), Inches(1)).text_frame, "text", "theirs box"))
    s = P.merge(base, o, t, "d.pptx")
    assert not s.conflicts
    out = s.build_output()
    assert s.validate(out).ok
    sl = pptx.Presentation(io.BytesIO(out)).slides[0]
    ids = [sh.shape_id for sh in sl.shapes]
    assert len(ids) == len(set(ids)) == 4
    assert {sh.text_frame.text for sh in sl.shapes} >= {"ours box", "theirs box"}


def test_pptx_slide_deleted_vs_edited_conflict_and_reorder_diff():
    base = deck([("One", "a"), ("Two", "b"), ("Three", "c")])

    def delete_second(p):
        lst = p.slides._sldIdLst
        lst.remove(lst[1])
    base = edit_deck(base, lambda p: setattr(p.slides[1].notes_slide.notes_text_frame, "text", "notes two"))
    removed = edit_deck(base, delete_second)
    edited = edit_deck(base, lambda p: setattr(p.slides[1].placeholders[1], "text", "b edited"))
    for o, t, keeper in ((removed, edited, "theirs"), (edited, removed, "ours")):
        for choice in ("ours", "theirs"):
            s = P.merge(base, o, t, "d.pptx")
            assert len(s.conflicts) == 1 and s.conflicts[0].category == "slide"
            s.resolve(s.conflicts[0].id, choice)
            out = s.build_output()
            assert s.validate(out).ok
            txt = P.textconv(out)
            kept = choice == keeper
            assert ("b edited" in txt) == kept and ("notes two" in txt) == kept
            assert txt.count("== Slide") == (3 if kept else 2)
    # removed on one side, untouched on the other: clean
    s = P.merge(base, edit_deck(base, lambda p: setattr(p.slides[0].shapes.title, "text", "One!")), removed, "d.pptx")
    assert not s.conflicts and P.textconv(s.build_output()).count("== Slide") == 2

    def move(p):
        lst = p.slides._sldIdLst
        el = lst[2]
        lst.remove(el)
        lst.insert(0, el)
    fd = P.diff(base, edit_deck(base, move), "d.pptx")
    assert any(c.kind == "slide_moved" for c in fd.changes)
    assert fd.view["kind"] == "document" and len(fd.view["sections"]) == 3


def test_word_merge_through_git(repo):
    repo.install_driver()
    (repo.path / ".gitattributes").write_text("*.docx diff=binarygit merge=binarygit\n", encoding="utf-8")
    base = make_doc(["One.", "Two.", "Three."])
    repo.write("doc.docx", base)
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.write("doc.docx", edit_doc(base, lambda d: setattr(d.paragraphs[2], "text", "Three (feature).")))
    repo.commit("feature")
    repo.git("checkout", "-q", "main")
    repo.write("doc.docx", edit_doc(base, lambda d: setattr(d.paragraphs[0], "text", "One (main).")))
    repo.commit("main")
    res = repo.git("merge", "-q", "feature", "-m", "merge", check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    assert texts(repo.read("doc.docx"))[0] == ["One (main).", "Two.", "Three (feature)."]
    # textconv makes git diff readable
    diff = repo.git("diff", "HEAD~1", "HEAD", "--", "doc.docx").stdout
    assert "Three (feature)." in diff

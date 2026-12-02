"""Phase 4 (#16): workbook lint and the pre-commit hook."""

import re

import factory
from binarygit.cli import main
from binarygit.services.lint import lint_workbook


def rules(findings):
    return sorted({(f.rule, f.severity) for f in findings})


def test_clean_workbook_has_no_findings():
    assert lint_workbook(factory.build(), "b.xlsx") == []


def test_broken_reference_and_error_values():
    def m(wb):
        wb["Sales"]["E2"] = "=#REF!+B2"
        wb["Notes"]["B1"] = "#DIV/0!"          # openpyxl stores this as an error value
        wb["Notes"]["B2"] = "#N/A"
    found = lint_workbook(factory.build(m), "b.xlsx")
    assert ("broken-reference", "error") in rules(found)
    errs = {(f.ref, f.severity) for f in found if f.rule == "error-value"}
    assert ("B1", "error") in errs and ("B2", "warning") in errs


def test_formula_with_cached_error_result():
    def poison(data):
        def fn(parts):
            # Summary: B1 =Sales!D12 (openpyxl writes <v /> or <v/> depending on lxml)
            x = re.sub(r"<v\s*/>|<v></v>", "<v />", parts["xl/worksheets/sheet2.xml"].decode())
            x = x.replace("<f>Sales!D12</f><v />", '<f>Sales!D12</f><v>#REF!</v>').replace(
                '<c r="B1"><f>', '<c r="B1" t="e"><f>', 1)
            parts["xl/worksheets/sheet2.xml"] = x.encode()
        return factory.rewrite(data, fn)
    found = lint_workbook(poison(factory.build()), "b.xlsx")
    assert any(f.rule == "error-value" and f.ref == "B1" and "evaluates to #REF!" in f.message for f in found)


def test_hardcoded_value_in_formula_column():
    found = lint_workbook(factory.build(lambda wb: wb["Sales"].__setitem__("D5", 999)), "b.xlsx")
    hc = [f for f in found if f.rule == "hardcoded-value"]
    assert [(f.sheet, f.ref) for f in hc] == [("Sales", "D5")]
    assert "=B4+C4" in hc[0].message or "=B6+C6" in hc[0].message


def test_formula_replaced_compared_with_previous():
    prev = factory.build()
    new = factory.build(lambda wb: wb["Sales"].__setitem__("D5", 999))
    found = lint_workbook(new, "b.xlsx", previous=prev)
    assert any(f.rule == "formula-replaced" and f.ref == "D5" for f in found)


def test_external_link_to_missing_file(tmp_path):
    def link(parts):
        parts["xl/externalLinks/externalLink1.xml"] = (
            b'<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            b'<externalBook r:id="rId1"/></externalLink>')
        parts["xl/externalLinks/_rels/externalLink1.xml.rels"] = (
            b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            b'externalLinkPath" Target="Prices.xlsx" TargetMode="External"/></Relationships>')
        r = parts["xl/_rels/workbook.xml.rels"].decode().replace(
            "</Relationships>", '<Relationship Id="rIdX" Type="http://schemas.openxmlformats.org/officeDocument/'
                                '2006/relationships/externalLink" Target="externalLinks/externalLink1.xml"/></Relationships>')
        parts["xl/_rels/workbook.xml.rels"] = r.encode()
        ct = parts["[Content_Types].xml"].decode().replace(
            "</Types>", '<Override PartName="/xl/externalLinks/externalLink1.xml" ContentType="application/'
                        'vnd.openxmlformats-officedocument.spreadsheetml.externalLink+xml"/></Types>')
        parts["[Content_Types].xml"] = ct.encode()
    data = factory.rewrite(factory.build(), link)
    found = lint_workbook(data, "b.xlsx", repo_root=tmp_path)
    ext = [f for f in found if f.rule == "external-link"]
    assert ext and "Prices.xlsx" in ext[0].message and "not found" in ext[0].message
    (tmp_path / "Prices.xlsx").write_bytes(b"x")
    ext = [f for f in lint_workbook(data, "b.xlsx", repo_root=tmp_path) if f.rule == "external-link"]
    assert ext and "not found" not in ext[0].message


def test_cli_lint_exit_codes(tmp_path, capsys):
    good = tmp_path / "good.xlsx"
    good.write_bytes(factory.build())
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(factory.build(lambda wb: wb["Sales"].__setitem__("E2", "=#REF!")))
    warn = tmp_path / "warn.xlsx"
    warn.write_bytes(factory.build(lambda wb: wb["Sales"].__setitem__("D5", 999)))
    assert main(["lint", str(good)]) == 0
    assert main(["lint", str(bad)]) == 1
    assert "broken-reference" in capsys.readouterr().out
    assert main(["lint", str(warn)]) == 0
    assert main(["lint", str(warn), "--strict"]) == 1
    assert main(["lint", str(warn), "--strict", "--disable", "hardcoded-value"]) == 0


def test_pre_commit_hook_blocks_broken_workbook(repo):
    repo.install_driver()
    assert main(["install", "--repo", str(repo.path), "--hook"]) == 0
    repo.commit("attrs", ".gitattributes")
    repo.write("b.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("E2", "=#REF!*2")))
    repo.git("add", "b.xlsx")
    res = repo.git("commit", "-m", "broken", check=False)
    assert res.returncode != 0
    assert "broken-reference" in res.stdout + res.stderr
    repo.write("b.xlsx", factory.build())
    repo.git("add", "b.xlsx")
    res = repo.git("commit", "-q", "-m", "fixed", check=False)
    assert res.returncode == 0, res.stdout + res.stderr


def test_hook_does_not_overwrite_foreign_hook(repo):
    hook = repo.path / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho mine\n")
    assert main(["install", "--repo", str(repo.path), "--hook"]) == 2
    assert hook.read_text() == "#!/bin/sh\necho mine\n"

"""End-to-end GUI check with Playwright (uses the installed Chrome).

    pip install playwright
    python tools/ui_check.py [work-dir]

Generates demo repositories, starts ``binarygit serve`` and verifies the merge
page (operation labels, result preview, undo/clear, decisions restored after a
server restart) and the diff viewer (merged cells, range outlines).
Screenshots are written to <work-dir>/ui/.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SP = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="binarygit-ui-"))
PY = sys.executable
OUT = SP / "ui"
OUT.mkdir(parents=True, exist_ok=True)
DEMO = SP / f"demo_ui_{int(time.time())}"
PORT = 8797
ENV = dict(os.environ, BINARYGIT_HOME=str(SP / "uihome"))


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)


def start(repo):
    p = subprocess.Popen([PY, "-m", "binarygit", "serve", "--no-browser", "--port", str(PORT), "--repo", str(repo)],
                         env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=1)
            return p
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("server did not start")


if DEMO.exists():
    shutil.rmtree(DEMO, ignore_errors=True)
subprocess.run([PY, str(ROOT / "examples" / "make_demo_repos.py"), str(DEMO)], check=True, capture_output=True)
conf = DEMO / "cell-conflicts"
git(conf, "merge", "--no-edit", "feature")

from playwright.sync_api import sync_playwright  # noqa: E402

results = []


def check(name, ok, extra=""):
    results.append((name, bool(ok), extra))
    print(("PASS " if ok else "FAIL ") + name + (f"  {extra}" if extra else ""))


srv = start(conf)
try:
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        page = b.new_page(viewport={"width": 1500, "height": 1100})
        page.goto(f"http://127.0.0.1:{PORT}/#/merge")
        page.get_by_role("button", name="Resolve").first.click()
        page.get_by_text("Preview merged result").wait_for()
        check("labels shown", page.get_by_text("current branch").count() > 0)
        page.get_by_text("Preview merged result").click()
        page.locator(".result-grid .g-cell").first.wait_for()
        time.sleep(0.5)
        n_conf = page.locator(".result-grid .org-conflict").count()
        n_theirs = page.locator(".result-grid .org-theirs").count()
        check("preview shows conflict cells", n_conf >= 1, f"{n_conf} conflict cells")
        check("preview shows cells from theirs", n_theirs >= 1, f"{n_theirs} theirs cells")
        page.screenshot(path=str(OUT / "1_preview.png"), full_page=True)
        # resolve the cell_value conflict with theirs
        page.get_by_role("button", name="Use theirs").first.click()
        page.get_by_text("Decision cleared").count()
        time.sleep(1)
        check("undo enabled after a decision", page.get_by_role("button", name="↶ Undo").is_enabled())
        check("clear button on resolved conflict", page.get_by_role("button", name="Clear").count() >= 1)
        n_res = page.locator(".result-grid .org-resolved").count()
        check("preview marks resolved conflict", n_res >= 1, f"{n_res}")
        page.screenshot(path=str(OUT / "2_resolved.png"), full_page=True)
        page.get_by_role("button", name="↶ Undo").click()
        time.sleep(1)
        check("undo returns to unresolved", page.get_by_role("button", name="Clear").count() == 0)
        # decide again, then restart the server and reopen
        page.get_by_role("button", name="Use theirs").first.click()
        time.sleep(1)
        b.close()
    srv.terminate()
    srv.wait()
    srv = start(conf)
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        page = b.new_page(viewport={"width": 1500, "height": 1100})
        page.goto(f"http://127.0.0.1:{PORT}/#/merge")
        page.get_by_role("button", name="Resolve").first.click()
        page.get_by_text("Preview merged result").wait_for()
        time.sleep(0.5)
        check("decision restored after server restart", page.get_by_text("Restored 1 saved decision").count() == 1)
        page.screenshot(path=str(OUT / "3_restored.png"), full_page=True)
        b.close()
finally:
    srv.terminate()

# branches: merge preview, then merge -> conflicts page
brepo = DEMO / "sheet-conflicts"
srv = start(brepo)
try:
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        page = b.new_page(viewport={"width": 1500, "height": 1000})
        page.goto(f"http://127.0.0.1:{PORT}/#/branches")
        page.get_by_role("button", name="Merge…").first.click()
        page.get_by_text("Merge preview: feature").wait_for(timeout=30000)
        check("merge preview predicts conflicts", page.get_by_text("3 conflict(s) expected").count() == 1)
        check("preview lists the workbook", page.get_by_text("budget.xlsx").count() >= 1)
        head_before = git(brepo, "rev-parse", "HEAD").stdout
        check("preview changed nothing", git(brepo, "status", "--porcelain").stdout.strip() == "")
        page.screenshot(path=str(OUT / "5_branches_preview.png"), full_page=True)
        page.get_by_role("button", name="Merge feature into main…").click()
        page.locator(".modal").get_by_role("button", name="Merge").click()
        page.get_by_role("button", name="Resolve").first.wait_for(timeout=30000)
        check("merge stopped and opened conflicts page", "#/merge" in page.url)
        check("repository is merging", git(brepo, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0)
        b.close()
finally:
    srv.terminate()

# diff viewer: merged cells and range-level changes
diffrepo = DEMO / "clean-merge"
import openpyxl  # noqa: E402
from openpyxl.formatting.rule import CellIsRule  # noqa: E402
from openpyxl.styles import PatternFill  # noqa: E402

wb = openpyxl.load_workbook(diffrepo / "budget.xlsx")
ws = wb["Budget"]
ws.merge_cells("G20:I20")
ws["G20"] = "Merged note"
ws.conditional_formatting.add("C2:C9", CellIsRule(operator="greaterThan", formula=["5000"], fill=PatternFill("solid", fgColor="FFFF00")))
wb.save(diffrepo / "budget.xlsx")
srv = start(diffrepo)
try:
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        page = b.new_page(viewport={"width": 1500, "height": 1000})
        page.goto(f"http://127.0.0.1:{PORT}/#/diff?path=budget.xlsx&old=HEAD&new=WORKTREE")
        page.locator(".g-cell").first.wait_for(timeout=30000)
        time.sleep(1)
        merged = page.locator(".g-cell.merged")
        check("merged cells drawn spanning", merged.count() >= 1, f"{merged.count()} merged cells")
        ranges = page.locator(".g-range")
        check("range-level changes outlined", ranges.count() >= 1, f"{ranges.count()} outlines")
        if merged.count():
            box = merged.last.bounding_box()
            check("merged cell spans 3 columns", box and box["width"] > 250, f"width={box and round(box['width'])}")
        page.screenshot(path=str(OUT / "4_diff_ranges.png"), full_page=False)
        b.close()
finally:
    srv.terminate()

# phase 5: Word / PowerPoint / JSON / SQLite views, cell history, "keep both" option
import json as _json  # noqa: E402
import sqlite3  # noqa: E402

import docx  # noqa: E402
import pptx  # noqa: E402

frepo = DEMO / "formats"
frepo.mkdir()
git(frepo, "init", "-q", "-b", "main")
for k, v in (("user.name", "UI"), ("user.email", "ui@example.invalid"), ("commit.gpgsign", "false"), ("core.autocrlf", "false")):
    git(frepo, "config", k, v)
subprocess.run([PY, "-m", "binarygit", "install", "--repo", str(frepo), "--formats", "excel,word,powerpoint,sqlite,json"],
               check=True, capture_output=True, env=ENV)


def save_doc(paras):
    d = docx.Document()
    for p in paras:
        d.add_paragraph(p)
    d.save(frepo / "report.docx")


def save_deck(slides):
    p = pptx.Presentation()
    for title, body in slides:
        s = p.slides.add_slide(p.slide_layouts[1])
        s.shapes.title.text = title
        s.placeholders[1].text = body
    p.save(frepo / "deck.pptx")


def save_db(stmts):
    (frepo / "app.sqlite").unlink(missing_ok=True)
    c = sqlite3.connect(frepo / "app.sqlite")
    c.executescript("CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT, age INT);" + stmts)
    c.commit()
    c.close()


def save_book(value):
    wb = openpyxl.Workbook()
    wb.active.title = "Data"
    for i in range(1, 6):
        wb.active.cell(i, 1, f"r{i}")
        wb.active.cell(i, 2, i)
    wb.active["B3"] = value
    wb.save(frepo / "book.xlsx")


save_doc(["Quarterly report", "Revenue grew by five percent.", "Costs were flat.", "Outlook is stable."])
save_deck([("Overview", "Three things"), ("Details", "Numbers"), ("Next steps", "Plan")])
(frepo / "config.json").write_text(_json.dumps({"name": "app", "tags": ["a", "b"], "limits": {"max": 10}}, indent=2) + "\n")
save_db("INSERT INTO users VALUES (1,'ann',30),(2,'bob',40),(3,'cy',50);")
save_book(3)
git(frepo, "add", "-A")
git(frepo, "commit", "-q", "-m", "base")
save_book(30)
git(frepo, "commit", "-q", "-am", "B3 to 30")
# working-tree changes for the diff views
save_doc(["Quarterly report", "Revenue grew by seven percent.", "Outlook is stable.", "New closing remarks."])
save_deck([("Overview", "Three things"), ("Details", "Numbers changed"), ("Next steps", "Plan"), ("Questions", "")])
(frepo / "config.json").write_text(_json.dumps({"name": "app", "tags": ["a", "b", "c"], "limits": {"max": 20}}, indent=2) + "\n")
save_db("INSERT INTO users VALUES (1,'Ann',30),(3,'cy',51),(4,'dee',20);")
save_book(300)

srv = start(frepo)
try:
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        page = b.new_page(viewport={"width": 1500, "height": 1000})
        page.goto(f"http://127.0.0.1:{PORT}/#/diff?path=report.docx&old=HEAD&new=WORKTREE")
        page.locator(".docview").wait_for(timeout=30000)
        check("Word diff uses the document view", page.locator(".docview-prose").count() == 1)
        check("Word: changed words highlighted", page.locator("mark.seg-add").count() >= 1,
              f"{page.locator('mark.seg-add').count()} highlights")
        check("Word: added and removed paragraphs", page.locator(".doc-cell.doc-add").count() >= 1 and page.locator(".doc-cell.doc-del").count() >= 1)
        page.locator(".cl-row").nth(1).click()
        time.sleep(0.5)
        check("clicking a change selects its paragraph", page.locator(".doc-row.sel").count() == 1)
        page.screenshot(path=str(OUT / "6_word_diff.png"), full_page=False)

        page.goto(f"http://127.0.0.1:{PORT}/#/diff?path=deck.pptx&old=HEAD&new=WORKTREE")
        page.locator(".docview").wait_for(timeout=30000)
        tabs = page.locator(".sheet-tab")
        check("PowerPoint: one tab per slide", tabs.count() == 4, f"{tabs.count()} tabs")
        check("PowerPoint: added slide marked", page.locator(".sheet-tab.st-added").count() == 1)
        page.screenshot(path=str(OUT / "7_pptx_diff.png"), full_page=False)

        page.goto(f"http://127.0.0.1:{PORT}/#/diff?path=config.json&old=HEAD&new=WORKTREE")
        page.locator(".docview-code").wait_for(timeout=30000)
        check("JSON diff shows code view with changes", page.locator(".doc-row.doc-modified, .doc-row.doc-added").count() >= 2)

        page.goto(f"http://127.0.0.1:{PORT}/#/diff?path=app.sqlite&old=HEAD&new=WORKTREE")
        page.locator(".g-cell").first.wait_for(timeout=30000)
        check("SQLite diff shows the table as a grid", page.get_by_role("tab", name="users").count() == 1)
        check("SQLite: changed cells highlighted", page.locator(".g-cell.hl-modified").count() >= 2)
        page.screenshot(path=str(OUT / "8_sqlite_diff.png"), full_page=False)

        page.goto(f"http://127.0.0.1:{PORT}/#/diff?path=book.xlsx&old=HEAD&new=WORKTREE")
        page.locator(".g-cell").first.wait_for(timeout=30000)
        page.locator(".cl-row").first.click()
        page.get_by_role("button", name="History of B3").click()
        page.locator(".ch-item").first.wait_for(timeout=30000)
        items = page.locator(".ch-item")
        check("cell history lists every version", items.count() == 3, f"{items.count()} entries")
        page.screenshot(path=str(OUT / "9_cell_history.png"), full_page=False)
        b.close()
finally:
    srv.terminate()

# a JSON conflict where both branches insert at the same place: "keep both" buttons
git(frepo, "checkout", "-q", "--", ".")
git(frepo, "checkout", "-q", "-b", "feature")
(frepo / "config.json").write_text(_json.dumps({"name": "app", "tags": ["a", "x", "b"], "limits": {"max": 10}}, indent=2) + "\n")
git(frepo, "commit", "-q", "-am", "feature tag")
git(frepo, "checkout", "-q", "main")
(frepo / "config.json").write_text(_json.dumps({"name": "app", "tags": ["a", "y", "b"], "limits": {"max": 10}}, indent=2) + "\n")
git(frepo, "commit", "-q", "-am", "main tag")
git(frepo, "merge", "--no-edit", "feature")
srv = start(frepo)
try:
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        page = b.new_page(viewport={"width": 1500, "height": 1000})
        page.goto(f"http://127.0.0.1:{PORT}/#/merge?path=config.json")
        page.locator(".conflict").first.wait_for(timeout=30000)
        btn = page.get_by_role("button", name="Keep both (ours first)")
        check("JSON conflict offers 'Keep both'", btn.count() == 1)
        btn.click()
        page.locator(".res-badge.res-both").wait_for(timeout=15000)
        check("'Keep both' resolves the conflict", page.locator(".res-badge.res-both").count() == 1)
        page.screenshot(path=str(OUT / "10_keep_both.png"), full_page=False)
        # Phase 14: merged-result preview for a non-Excel file, against ours then theirs
        page.get_by_text("Preview merged result").click()
        page.locator(".result-diff").wait_for(timeout=30000)
        page.wait_for_function("() => (document.querySelector('.result-diff')?.innerText || '').includes('merged result')",
                               timeout=30000)
        txt = " ".join(page.locator(".result-diff").inner_text().split())
        # keep both -> tags [a, y, x, b]: against ours ([a, y, b]) the result adds tags[2]
        check("JSON merged-result preview shows the change against ours", "1 change" in txt and "$.tags[2] added" in txt,
              txt[:300])
        page.locator(".result-diff").get_by_role("tab").nth(1).click()
        # against theirs ([a, x, b]) the result adds tags[1]
        page.wait_for_function("() => (document.querySelector('.result-diff')?.innerText || '').includes('$.tags[1]')",
                               timeout=30000)
        check("merged-result preview switches to theirs", True)
        page.screenshot(path=str(OUT / "10b_result_preview.png"), full_page=False)
        b.close()
finally:
    srv.terminate()

# Phase 8: `binarygit difftool` serves a prepared comparison and the page shows it
old_book, new_book = SP / "dt_old.xlsx", SP / "dt_new.xlsx"
for target, value in ((old_book, 3), (new_book, 33)):
    wbx = openpyxl.Workbook()
    wbx.active["B3"] = value
    wbx.save(target)
dt = subprocess.Popen([PY, "-m", "binarygit", "difftool", str(old_book), str(new_book), "budget.xlsx", "--no-browser"],
                      env=ENV, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
try:
    line = dt.stdout.readline()
    url = line.rsplit(" - ", 1)[-1].strip()
    check("difftool prints the comparison address", "#/diff?preset=" in url, line.strip())
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        page = b.new_page(viewport={"width": 1500, "height": 1000})
        page.goto(url)
        page.locator(".g-cell").first.wait_for(timeout=30000)
        check("difftool page shows the workbook diff", page.get_by_text("budget.xlsx").count() >= 1
              and page.locator(".g-cell.hl-modified").count() >= 1)
        page.screenshot(path=str(OUT / "11_difftool.png"), full_page=False)
        b.close()
    check("difftool exits once the page has loaded", dt.wait(timeout=30) == 0)
finally:
    if dt.poll() is None:
        dt.kill()

# Phase 11: image diff view (before / after / changed pixels)
from PIL import Image as _PILImage  # noqa: E402

img_old, img_new = SP / "img_old.png", SP / "img_new.png"
_im = _PILImage.new("RGB", (120, 80), (30, 90, 200))
_im.save(img_old)
for _x in range(40, 60):
    for _y in range(20, 30):
        _im.putpixel((_x, _y), (250, 220, 0))
_im.save(img_new)
dt = subprocess.Popen([PY, "-m", "binarygit", "difftool", str(img_old), str(img_new), "logo.png", "--no-browser"],
                      env=ENV, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
try:
    url = dt.stdout.readline().rsplit(" - ", 1)[-1].strip()
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        page = b.new_page(viewport={"width": 1400, "height": 1000})
        page.goto(url)
        page.locator(".imgv").wait_for(timeout=30000)
        check("image diff opens on the changed pixels", page.get_by_alt_text("changed pixels").count() == 1)
        check("image diff lists the changed area", page.get_by_text("200 pixel(s) changed").count() >= 1)
        page.get_by_role("tab", name="Side by side").click()
        check("image diff side by side shows both versions", page.locator(".imgv-pair img").count() == 2)
        page.get_by_role("tab", name="Changed pixels").click()
        page.screenshot(path=str(OUT / "12_image_diff.png"), full_page=False)
        b.close()
finally:
    if dt.poll() is None:
        dt.wait(timeout=30)

print("SUMMARY", sum(ok for _, ok, _ in results), "/", len(results))
sys.exit(0 if all(ok for _, ok, _ in results) else 1)

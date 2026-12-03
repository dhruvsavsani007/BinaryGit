import { strict as assert } from "assert";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { test } from "node:test";
import { binarygitHome, conflictedSupported, findInstalled, installCandidates, isSupported, parseLauncherOutput, readServerState, relativeTo, viewLink } from "../links";

test("supported files", () => {
  assert.ok(isSupported("Budget.XLSX"));
  assert.ok(isSupported("deck.pptx") && isSupported("a/b/notes.odt") && isSupported("x.parquet"));
  assert.ok(!isSupported("readme.md") && !isSupported("xlsx"));
});

test("launcher output gives the address", () => {
  assert.equal(parseLauncherOutput("BinaryGit is running in the background: http://127.0.0.1:8765/  (log: x)"), "http://127.0.0.1:8765/");
  assert.equal(parseLauncherOutput("BinaryGit is already running: http://127.0.0.1:51234/\n"), "http://127.0.0.1:51234/");
  assert.equal(parseLauncherOutput("BinaryGit did not start"), null);
});

test("server state file", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bg-ext-"));
  assert.equal(readServerState(dir), null);
  fs.writeFileSync(path.join(dir, "server.json"), JSON.stringify({ url: "http://127.0.0.1:8765/", pid: 1 }));
  assert.equal(readServerState(dir), "http://127.0.0.1:8765/");
  fs.writeFileSync(path.join(dir, "server.json"), JSON.stringify({ url: "http://evil.example/" }));
  assert.equal(readServerState(dir), null, "only a local server is trusted");
  assert.equal(binarygitHome({ BINARYGIT_HOME: dir }), dir);
});

test("links into the GUI", () => {
  const root = path.join(os.tmpdir(), "My Repo");
  const m = viewLink("http://127.0.0.1:8765/", "merge", root, `sheets${path.sep}Budget 2026.xlsx`);
  const u = new URL(m.replace("#/merge?", "?"));
  assert.ok(m.startsWith("http://127.0.0.1:8765/#/merge?"));
  assert.equal(u.searchParams.get("repo"), root);
  assert.equal(u.searchParams.get("path"), "sheets/Budget 2026.xlsx");
  const d = new URL(viewLink("http://127.0.0.1:8765", "diff", root, "a.docx").replace("#/diff?", "?"));
  assert.equal(d.searchParams.get("old"), "HEAD");
  assert.equal(d.searchParams.get("new"), "WORKTREE");
});

test("relative paths and conflicts", () => {
  const root = path.join(os.tmpdir(), "repo");
  assert.equal(relativeTo(root, path.join(root, "a", "b.xlsx")), "a/b.xlsx");
  assert.equal(relativeTo(root, path.join(os.tmpdir(), "elsewhere.xlsx")), null);
  assert.deepEqual(conflictedSupported("budget.xlsx\r\nREADME.md\nslides/deck.pptx\n\n"), ["budget.xlsx", "slides/deck.pptx"]);
});

test("installed copies are found without PATH", () => {
  const env = { LOCALAPPDATA: "C:/Users/me/AppData/Local", ProgramFiles: "C:/Program Files", USERPROFILE: "C:/Users/me" };
  const c = installCandidates(env, "win32");
  assert.equal(c[0], path.join("C:/Users/me/AppData/Local", "Programs", "BinaryGit", "binarygit.exe"));
  assert.ok(c.includes(path.join("C:/Program Files", "BinaryGit", "binarygit.exe")));
  assert.equal(findInstalled((p) => p === c[1], env, "win32"), c[1]);
  assert.equal(findInstalled(() => false, env, "win32"), null);
  assert.ok(installCandidates({ HOME: "/home/me" }, "linux").includes("/usr/bin/binarygit"));
});

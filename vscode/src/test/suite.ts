/**
 * Runs inside VS Code (see runInVsCode.ts): the extension starts BinaryGit
 * and builds links to a real conflicted workbook.  Uses "clipboard" so no
 * browser opens.
 */
import { strict as assert } from "assert";
import * as http from "http";
import * as path from "path";
import * as vscode from "vscode";

function get(url: string): Promise<string> {
  return new Promise((resolve, reject) => {
    http.get(url, (res) => {
      let b = "";
      res.on("data", (d) => (b += d));
      res.on("end", () => resolve(b));
    }).on("error", reject);
  });
}

export async function run(): Promise<void> {
  const repo = process.env.BG_TEST_REPO!;
  const cfg = vscode.workspace.getConfiguration("binarygit");
  await cfg.update("command", process.env.BG_TEST_COMMAND, vscode.ConfigurationTarget.Global);
  await cfg.update("openIn", "clipboard", vscode.ConfigurationTarget.Global);
  await cfg.update("watchConflicts", false, vscode.ConfigurationTarget.Global);
  const ext = vscode.extensions.getExtension("binarygit.binarygit");
  assert.ok(ext, "extension installed");
  await ext!.activate();
  const results: string[] = [];

  const app = (await vscode.commands.executeCommand("binarygit.openApp")) as string;
  assert.match(app, /^http:\/\/127\.0\.0\.1:\d+\/#\/dashboard\?repo=/);
  const base = app.split("#")[0];
  assert.equal(JSON.parse(await get(base + "api/ping")).app, "binarygit");
  results.push("openApp started BinaryGit: " + base);

  const file = vscode.Uri.file(path.join(repo, "budget.xlsx"));
  const merge = (await vscode.commands.executeCommand("binarygit.openMerge", file)) as string;
  const q = new URLSearchParams(merge.split("?")[1]);
  assert.ok(merge.startsWith(base + "#/merge?"));
  assert.equal(q.get("path"), "budget.xlsx");
  assert.equal(path.normalize(q.get("repo")!).toLowerCase(), path.normalize(repo).toLowerCase());
  assert.equal(await vscode.env.clipboard.readText(), merge);
  results.push("openMerge link: " + merge);

  // the link opens the conflict in the server
  const conflicts = JSON.parse(await get(`${base}api/conflicts?repo=${encodeURIComponent(repo)}`));
  assert.ok(JSON.stringify(conflicts).includes("budget.xlsx"), "server sees the conflicted workbook");

  const pick = (await vscode.commands.executeCommand("binarygit.showConflicts")) as string;
  assert.equal(pick, merge, "one conflict: opened directly");

  const diff = (await vscode.commands.executeCommand("binarygit.openDiff", vscode.Uri.file(path.join(repo, "notes.docx")))) as string;
  assert.ok(diff.includes("#/diff?") && diff.includes("path=notes.docx") && diff.includes("new=WORKTREE"));
  results.push("openDiff link: " + diff);
  console.log("BINARYGIT-EXTENSION-TEST OK\n" + results.join("\n"));
}

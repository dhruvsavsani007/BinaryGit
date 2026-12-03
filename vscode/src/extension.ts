/**
 * BinaryGit for VS Code: open conflicted (and changed) Excel, Word,
 * PowerPoint, LibreOffice, SQLite, Parquet and image files in BinaryGit's
 * merge and diff views.
 *
 * The extension does not merge anything itself: it starts (or reuses) the
 * BinaryGit server of this user - ``binarygit gui --no-browser`` - and opens
 * the right page of its GUI in VS Code's Simple Browser or the system browser.
 */
import { execFile } from "child_process";
import * as http from "http";
import * as path from "path";
import * as vscode from "vscode";
import {
  binarygitHome,
  findInstalled,
  conflictedSupported,
  isSupported,
  parseLauncherOutput,
  readServerState,
  relativeTo,
  View,
  viewLink,
} from "./links";

let status: vscode.StatusBarItem;
let lastConflicts = "";
const output = () => (channel ??= vscode.window.createOutputChannel("BinaryGit"));
let channel: vscode.OutputChannel | undefined;

function config() {
  const c = vscode.workspace.getConfiguration("binarygit");
  return {
    command: c.get<string>("command") || "binarygit",
    openIn: c.get<string>("openIn") || "vscode",
    watchConflicts: c.get<boolean>("watchConflicts") ?? true,
  };
}

function run(cmd: string, args: string[], cwd?: string, timeout = 60000): Promise<string> {
  return new Promise((resolve, reject) => {
    execFile(cmd, args, { cwd, timeout, windowsHide: true, env: process.env }, (err, stdout, stderr) => {
      if (err) reject(new Error((stderr || stdout || err.message).toString().trim()));
      else resolve(stdout.toString());
    });
  });
}

function ping(url: string): Promise<boolean> {
  return new Promise((resolve) => {
    const req = http.get(url + "api/ping", { timeout: 1500 }, (res) => {
      let body = "";
      res.on("data", (d) => (body += d));
      res.on("end", () => {
        try {
          resolve(JSON.parse(body).app === "binarygit");
        } catch {
          resolve(false);
        }
      });
    });
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
  });
}

/** The running BinaryGit of this user, started when needed. */
export async function ensureServer(): Promise<string> {
  const known = readServerState(binarygitHome());
  if (known && (await ping(known))) return known;
  const { command } = config();
  // the configured command, then the installers' folders (VS Code keeps the PATH it was started with)
  const installed = findInstalled();
  const tries = [command, ...(installed && installed !== command ? [installed] : [])];
  let out: string | undefined;
  let firstError = "";
  for (const cmd of tries) {
    output().appendLine(`starting: ${cmd} gui --no-browser`);
    try {
      out = await run(cmd, ["gui", "--no-browser"]);
      break;
    } catch (e) {
      firstError ||= (e as Error).message;
      output().appendLine(`  failed: ${(e as Error).message}`);
    }
  }
  if (out === undefined) {
    throw new Error(
      `Could not start BinaryGit with "${command}" (${firstError}). Install it (the Windows installer, or ` +
        `pipx install binarygit) or set "binarygit.command" to its full path.`,
    );
  }
  output().appendLine(out.trim());
  const url = parseLauncherOutput(out) ?? readServerState(binarygitHome());
  if (!url) throw new Error(`BinaryGit did not report its address:\n${out}`);
  return url;
}

async function repoRoot(file: string): Promise<string> {
  const out = await run("git", ["rev-parse", "--show-toplevel"], path.dirname(file), 15000);
  return path.normalize(out.trim());
}

/** Open a link the way the user chose; returns the link (tests use "clipboard"). */
async function show(url: string): Promise<string> {
  const how = config().openIn;
  output().appendLine(`open ${url}`);
  if (how === "browser") await vscode.env.openExternal(vscode.Uri.parse(url));
  else if (how === "clipboard") await vscode.env.clipboard.writeText(url);
  else await vscode.commands.executeCommand("simpleBrowser.show", url);
  return url;
}

function targetFile(arg?: unknown): string | undefined {
  // explorer / editor title: a Uri; Source Control: a resource state with resourceUri
  const a = arg as { fsPath?: string; resourceUri?: vscode.Uri } | undefined;
  if (a?.resourceUri) return a.resourceUri.fsPath;
  if (a?.fsPath) return a.fsPath;
  const ed = vscode.window.activeTextEditor?.document.uri;
  if (ed?.scheme === "file") return ed.fsPath;
  const tab = vscode.window.tabGroups.activeTabGroup.activeTab?.input as { uri?: vscode.Uri } | undefined;
  return tab?.uri?.fsPath;
}

async function openFileView(view: View, arg?: unknown): Promise<string | undefined> {
  const file = targetFile(arg);
  if (!file) {
    void vscode.window.showWarningMessage("BinaryGit: select a file first.");
    return undefined;
  }
  try {
    const root = await repoRoot(file);
    const rel = relativeTo(root, file);
    if (!rel) throw new Error(`${file} is not inside the repository ${root}`);
    const base = await ensureServer();
    return await show(viewLink(base, view, root, rel));
  } catch (e) {
    void vscode.window.showErrorMessage(`BinaryGit: ${(e as Error).message}`);
    return undefined;
  }
}

async function workspaceRepos(): Promise<string[]> {
  const roots = new Set<string>();
  for (const f of vscode.workspace.workspaceFolders ?? []) {
    if (f.uri.scheme !== "file") continue;
    try {
      roots.add(await repoRoot(path.join(f.uri.fsPath, "x")));
    } catch {
      /* not a repository */
    }
  }
  return [...roots];
}

async function conflicts(): Promise<{ root: string; file: string }[]> {
  const out: { root: string; file: string }[] = [];
  for (const root of await workspaceRepos()) {
    try {
      const names = await run("git", ["diff", "--name-only", "--diff-filter=U"], root, 15000);
      for (const f of conflictedSupported(names)) out.push({ root, file: f });
    } catch {
      /* no repository or git missing */
    }
  }
  return out;
}

async function refreshStatus(): Promise<void> {
  if (!config().watchConflicts) {
    status.hide();
    return;
  }
  const items = await conflicts();
  if (!items.length) {
    status.hide();
    lastConflicts = "";
    return;
  }
  status.text = `$(git-merge) ${items.length} BinaryGit conflict${items.length === 1 ? "" : "s"}`;
  status.tooltip = "Office / binary files in conflict - click to resolve them in BinaryGit\n" + items.map((i) => i.file).join("\n");
  status.show();
  const key = items.map((i) => `${i.root}|${i.file}`).join(";");
  if (key !== lastConflicts) {
    lastConflicts = key;
    const pick = await vscode.window.showInformationMessage(
      `${items.length} file${items.length === 1 ? " is" : "s are"} in conflict that BinaryGit can merge cell by cell (${items[0].file}${items.length > 1 ? ", …" : ""}).`,
      "Resolve in BinaryGit",
    );
    if (pick) await vscode.commands.executeCommand("binarygit.showConflicts");
  }
}

export function activate(context: vscode.ExtensionContext) {
  status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  status.command = "binarygit.showConflicts";
  context.subscriptions.push(
    status,
    vscode.commands.registerCommand("binarygit.openMerge", (arg?: unknown) => openFileView("merge", arg)),
    vscode.commands.registerCommand("binarygit.openDiff", (arg?: unknown) => openFileView("diff", arg)),
    vscode.commands.registerCommand("binarygit.openHistory", (arg?: unknown) => openFileView("history", arg)),
    vscode.commands.registerCommand("binarygit.openApp", async () => {
      try {
        const base = await ensureServer();
        const repos = await workspaceRepos();
        return await show(repos[0] ? viewLink(base, "dashboard", repos[0]) : base);
      } catch (e) {
        void vscode.window.showErrorMessage(`BinaryGit: ${(e as Error).message}`);
        return undefined;
      }
    }),
    vscode.commands.registerCommand("binarygit.showConflicts", async () => {
      const items = await conflicts();
      if (!items.length) {
        void vscode.window.showInformationMessage("BinaryGit: no conflicted files that BinaryGit can merge.");
        return undefined;
      }
      const pick =
        items.length === 1
          ? items[0]
          : (
              await vscode.window.showQuickPick(
                items.map((i) => ({ label: i.file, description: path.basename(i.root), item: i })),
                { placeHolder: "Resolve which file in BinaryGit?" },
              )
            )?.item;
      if (!pick) return undefined;
      try {
        return await show(viewLink(await ensureServer(), "merge", pick.root, pick.file));
      } catch (e) {
        void vscode.window.showErrorMessage(`BinaryGit: ${(e as Error).message}`);
        return undefined;
      }
    }),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("binarygit")) void refreshStatus();
    }),
    vscode.window.onDidChangeWindowState((w) => {
      if (w.focused) void refreshStatus();
    }),
  );
  const timer = setInterval(() => {
    if (vscode.window.state.focused) void refreshStatus();
  }, 15000);
  context.subscriptions.push({ dispose: () => clearInterval(timer) });
  void refreshStatus();
  return { isSupported };
}

export function deactivate() {
  /* the BinaryGit server keeps running for the browser; quit it from its tray icon */
}

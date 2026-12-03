/**
 * Pure helpers of the BinaryGit extension (no VS Code API: unit-tested with
 * Node's test runner).
 */
import * as fs from "fs";
import * as os from "os";
import * as path from "path";

/** File types BinaryGit diffs and merges structurally (see binarygit/formats). */
export const SUPPORTED = [
  ".xlsx", ".xlsm", ".xltx", ".xltm", ".xls", ".xlsb",
  ".docx", ".docm", ".dotx", ".dotm",
  ".pptx", ".pptm", ".potx", ".potm",
  ".odt", ".ods", ".odp", ".ott", ".ots", ".otp",
  ".sqlite", ".sqlite3", ".db",
  ".parquet", ".pq",
  ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff",
];

export function isSupported(file: string): boolean {
  return SUPPORTED.includes(path.extname(file).toLowerCase());
}

/** BinaryGit's per-user folder (``BINARYGIT_HOME`` or ``~/.binarygit``). */
export function binarygitHome(env: NodeJS.ProcessEnv = process.env): string {
  return env.BINARYGIT_HOME || path.join(os.homedir(), ".binarygit");
}

/** The address of a BinaryGit started by ``binarygit gui`` (not checked for liveness). */
export function readServerState(home: string): string | null {
  try {
    const st = JSON.parse(fs.readFileSync(path.join(home, "server.json"), "utf-8"));
    return typeof st.url === "string" && /^http:\/\/127\.0\.0\.1:\d+\/$/.test(st.url) ? st.url : null;
  } catch {
    return null;
  }
}

/**
 * Where the BinaryGit installers put the program, in the order to try when
 * the command is not on PATH (VS Code keeps the PATH it was started with, so
 * a BinaryGit installed while VS Code was open is not found there).
 */
export function installCandidates(env: NodeJS.ProcessEnv = process.env, platform: string = process.platform): string[] {
  if (platform === "win32") {
    const out: string[] = [];
    for (const base of [env.LOCALAPPDATA && path.join(env.LOCALAPPDATA, "Programs"), env.ProgramFiles, env["ProgramFiles(x86)"]]) {
      if (base) out.push(path.join(base, "BinaryGit", "binarygit.exe"));
    }
    if (env.USERPROFILE) out.push(path.join(env.USERPROFILE, ".local", "bin", "binarygit.exe"));      // pipx
    return out;
  }
  const home = env.HOME ?? os.homedir();
  return ["/usr/bin/binarygit", "/opt/binarygit/binarygit", "/opt/homebrew/bin/binarygit", "/usr/local/bin/binarygit",
          path.join(home, ".local", "bin", "binarygit")];
}

/** The first existing installed BinaryGit, or null. */
export function findInstalled(exists: (p: string) => boolean = fs.existsSync, env: NodeJS.ProcessEnv = process.env,
                              platform: string = process.platform): string | null {
  return installCandidates(env, platform).find((p) => exists(p)) ?? null;
}

/** The address printed by ``binarygit gui`` ("running in the background: URL" / "already running: URL"). */
export function parseLauncherOutput(out: string): string | null {
  const m = /(https?:\/\/127\.0\.0\.1:\d+\/)/.exec(out);
  return m ? m[1] : null;
}

export type View = "merge" | "diff" | "dashboard" | "history";

/** A link into the BinaryGit GUI for one repository (and file). */
export function viewLink(base: string, view: View, repoRoot: string, relPath?: string, extra: Record<string, string> = {}): string {
  const q = new URLSearchParams({ repo: repoRoot });
  if (relPath) q.set("path", relPath.split(path.sep).join("/"));
  if (view === "diff") {
    q.set("old", extra.old ?? "HEAD");
    q.set("new", extra.new ?? "WORKTREE");
  }
  for (const [k, v] of Object.entries(extra)) if (!q.has(k)) q.set(k, v);
  return `${base.replace(/\/+$/, "/")}#/${view}?${q.toString()}`;
}

/** Repository-relative path with forward slashes, or null when the file is outside the repository. */
export function relativeTo(root: string, file: string): string | null {
  const rel = path.relative(root, file);
  if (!rel || rel.startsWith("..") || path.isAbsolute(rel)) return null;
  return rel.split(path.sep).join("/");
}

/** Conflicted files BinaryGit can merge, from ``git diff --name-only --diff-filter=U``. */
export function conflictedSupported(gitOutput: string): string[] {
  return gitOutput
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter((s) => s && isSupported(s));
}

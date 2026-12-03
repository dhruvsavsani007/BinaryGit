/**
 * Run the extension test (suite.ts) in an installed VS Code with a throwaway
 * profile:
 *
 *   node out/test/runInVsCode.js <Code executable> <repo with a conflict> <binarygit command> <work dir>
 */
import * as path from "path";
import { runTests } from "@vscode/test-electron";

async function main() {
  const [code, repo, command, work] = process.argv.slice(2);
  process.env.BG_TEST_REPO = repo;
  process.env.BG_TEST_COMMAND = command;
  process.env.BINARYGIT_HOME = path.join(work, "bghome");
  await runTests({
    vscodeExecutablePath: code,
    extensionDevelopmentPath: path.resolve(__dirname, "..", ".."),
    extensionTestsPath: path.resolve(__dirname, "suite.js"),
    launchArgs: [repo, "--disable-extensions", "--user-data-dir", path.join(work, "user"),
                 "--extensions-dir", path.join(work, "exts"), "--skip-welcome", "--skip-release-notes"],
    extensionTestsEnv: { BG_TEST_REPO: repo, BG_TEST_COMMAND: command, BINARYGIT_HOME: path.join(work, "bghome") },
  });
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});

"""Write a Homebrew formula for the standalone macOS build(s).

    python tools/make_homebrew.py --base-url URL ZIP [ZIP ...] [--out dist/binarygit.rb]

``ZIP`` are the release archives made by tools/build_exe.py on macOS
(``binarygit-<version>-macos-arm64.zip`` / ``-macos-x64.zip``);
``--base-url`` is where the release serves them (the GitHub release download
folder).  The formula installs the program into Homebrew's ``libexec`` and
links ``binarygit`` into the PATH; put it in a tap repository
(``homebrew-binarygit/Formula/binarygit.rb``) and install with
``brew install <owner>/binarygit/binarygit``.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TEMPLATE = '''class Binarygit < Formula
  desc "Diff and three-way merge for Excel, Word, PowerPoint and other binary files in Git"
  homepage "{homepage}"
  version "{version}"
  license "MIT"
{platforms}
  depends_on "git"

  def install
    libexec.install Dir["*"]
    bin.install_symlink libexec/"binarygit"
  end

  def caveats
    <<~EOS
      Set up Git to use BinaryGit (merge driver, diff textconv, mergetool):
        binarygit install --global
      Open the GUI in your browser (runs in the background):
        binarygit gui
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{{bin}}/binarygit --version")
  end
end
'''


def formula(zips: list[Path], base_url: str, version: str, homepage: str) -> str:
    by_arch: dict[str, tuple[str, str]] = {}
    for z in zips:
        m = re.search(r"-macos-(arm64|x64)\.zip$", z.name)
        if not m:
            raise SystemExit(f"{z.name}: expected binarygit-<version>-macos-<arm64|x64>.zip")
        by_arch[m.group(1)] = (f"{base_url.rstrip('/')}/{z.name}", hashlib.sha256(z.read_bytes()).hexdigest())
    if not by_arch:
        raise SystemExit("no macOS archive given")
    if len(by_arch) == 1:
        (arch, (url, sha)), = by_arch.items()
        block = (f'  # {"Apple silicon" if arch == "arm64" else "Intel"} build\n'
                 f'  depends_on arch: :{"arm64" if arch == "arm64" else "x86_64"}\n'
                 f'  url "{url}"\n  sha256 "{sha}"\n')
    else:
        block = "".join(f'  on_{"arm" if arch == "arm64" else "intel"} do\n    url "{url}"\n    sha256 "{sha}"\n  end\n'
                        for arch, (url, sha) in sorted(by_arch.items()))
    return TEMPLATE.format(homepage=homepage, version=version, platforms=block.rstrip("\n"))


def main() -> int:
    from binarygit import __version__
    ap = argparse.ArgumentParser()
    ap.add_argument("zips", nargs="+", type=Path)
    ap.add_argument("--base-url", required=True, help="e.g. https://github.com/OWNER/REPO/releases/download/vX.Y.Z")
    ap.add_argument("--homepage", default="https://github.com/dhruvsavsani007/BinaryGit")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "binarygit.rb")
    a = ap.parse_args()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(formula(a.zips, a.base_url, __version__, a.homepage), encoding="utf-8")
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

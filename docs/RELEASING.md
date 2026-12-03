# Releasing BinaryGit

A release is a version tag. Pushing `vX.Y.Z` runs `.github/workflows/release.yml`,
which builds and publishes everything:

| File | Built by | Where it goes |
|---|---|---|
| `binarygit-X.Y.Z-py3-none-any.whl`, `binarygit-X.Y.Z.tar.gz` | `python -m build` | GitHub release; PyPI when enabled |
| `binarygit-X.Y.Z-setup.exe` | `tools/build_installer.py` (Inno Setup) | GitHub release |
| `binarygit-X.Y.Z-windows-x64.zip`, `-macos-*.zip`, `-linux-x64.zip` | `tools/build_exe.py` (PyInstaller) | GitHub release |
| `binarygit_X.Y.Z_amd64.deb` | `tools/build_deb.py` (installed, run and removed on the runner) | GitHub release |
| `binarygit.rb` (Homebrew formula for the macOS zip) | `tools/make_homebrew.py` | GitHub release; copy it to your tap repository |
| `binarygit-X.Y.Z.vsix` (VS Code extension) | `npm run package` in `vscode/` | GitHub release |

## Steps

1. Set the version in `pyproject.toml`, `binarygit/__init__.py` and
   `vscode/package.json` (the workflow refuses a tag that does not match the
   package version; a test checks the extension's).
2. Merge to `main` and wait for CI to pass.
3. `git tag vX.Y.Z && git push origin vX.Y.Z`
4. Check the run in the Actions tab. The release appears under Releases.

*Run workflow* on the release workflow builds every file without publishing
anything (the files are attached to the run as artifacts).

## Signing the Windows installer (optional)

Without a certificate the installer and `binarygit.exe` are unsigned. They work,
but Windows SmartScreen shows "Windows protected your PC" on first run, and the
user must click *More info → Run anyway*.

To sign, get an Authenticode code-signing certificate (an OV or EV certificate
from a certificate authority, or a cloud signing service that issues a `.pfx`),
then add two repository secrets (*Settings → Secrets and variables → Actions*):

| Secret | Value |
|---|---|
| `WINDOWS_CERT_PFX_BASE64` | the `.pfx` file, base64-encoded (`[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx"))` in PowerShell) |
| `WINDOWS_CERT_PASSWORD` | the `.pfx` password |

The workflow then signs `binarygit.exe` (before zipping and packaging) and the
setup program, with an RFC 3161 timestamp, so signatures stay valid after the
certificate expires. The certificate file is deleted at the end of the job.
EV certificates kept on hardware tokens cannot be used this way. They need a
signing service or a self-hosted runner.

Locally: `python tools/build_installer.py --sign "signtool sign /f cert.pfx /p PASSWORD /fd sha256 /tr http://timestamp.digicert.com /td sha256 $f"`.

## Publishing to PyPI (optional)

The workflow uses PyPI *trusted publishing*: PyPI trusts this repository's
release workflow directly, so no API token is stored anywhere. One-time setup:

1. Sign in to <https://pypi.org>, open *Your projects → Publishing → Add a new
   pending publisher*, and enter: project name `binarygit`, the GitHub owner
   and repository, workflow `release.yml`, environment `pypi`.
2. In the GitHub repository, create an environment named `pypi`
   (*Settings → Environments*). Optionally require a reviewer, so every PyPI
   upload waits for approval.
3. Add the repository variable `PUBLISH_PYPI` = `true`
   (*Settings → Secrets and variables → Actions → Variables*).

The next tag then also uploads the wheel and sdist to PyPI, after the GitHub
release succeeds. A PyPI version can never be uploaded twice, so a failed
release must get a new version number.

`twine check --strict` runs on every build. It verifies the metadata and that
the README renders on PyPI. Links in the README to `docs/` are relative and
only work on GitHub.

## Building locally

```bash
cd frontend && npm run build && cd ..
pip install pyinstaller && python tools/build_exe.py      # dist/binarygit/ and the .zip
python tools/build_installer.py                          # needs Inno Setup 6 or 7 (ISCC.exe)
python -m build                                          # wheel + sdist
python tools/make_icon.py                                # regenerate packaging/binarygit.ico
python tools/build_deb.py                                # on Linux, after build_exe: dist/binarygit_X.Y.Z_<arch>.deb
python tools/make_homebrew.py --base-url URL dist/*-macos-*.zip   # dist/binarygit.rb
cd vscode && npm ci && npm test && npm run package       # dist/binarygit-X.Y.Z.vsix
```

The Homebrew formula downloads the macOS zip from the release, so the release
must be public (or the tap users need a token for a private repository).

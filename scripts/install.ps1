<#
.SYNOPSIS
  Install BinaryGit for the current user (no administrator rights needed).

.DESCRIPTION
  Creates a private Python environment in %LOCALAPPDATA%\BinaryGit, installs
  BinaryGit into it, puts a `binarygit` command on the user PATH and (with
  -ConfigureGit) registers the diff / merge drivers in the global Git config.
  Nothing outside that folder, the user PATH and (optionally) ~/.gitconfig is
  touched.  Run again to upgrade; use -Uninstall to remove everything.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -ConfigureGit
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Source dist\binarygit-0.2.0-py3-none-any.whl
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Uninstall
#>
[CmdletBinding()]
param(
  # what to pip-install: a wheel, a source folder or a requirement; default: this checkout
  [string]$Source = '',
  [string]$Prefix = (Join-Path $env:LOCALAPPDATA 'BinaryGit'),
  # also register the drivers in the global Git configuration (~/.gitconfig, global .gitattributes)
  [switch]$ConfigureGit,
  [string]$Formats = 'excel,word,powerpoint',
  # include pyarrow for row-level Parquet diffs (large download)
  [switch]$WithParquet,
  # add a Start menu shortcut that opens the GUI
  [switch]$Shortcut,
  # do not add the launcher folder to the user PATH (e.g. CI, testing)
  [switch]$NoPath,
  [switch]$Uninstall
)
$ErrorActionPreference = 'Stop'
if (-not $Source) { $Source = Split-Path -Parent $PSScriptRoot }   # default: this checkout
$bin = Join-Path $Prefix 'bin'
$venv = Join-Path $Prefix 'venv'
$exe = Join-Path $venv 'Scripts\binarygit.exe'
$startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'BinaryGit.lnk'

function Set-UserPath([string]$dir, [bool]$add) {
  $cur = [Environment]::GetEnvironmentVariable('Path', 'User')
  $parts = @($cur -split ';' | Where-Object { $_ -and ($_.TrimEnd('\') -ne $dir.TrimEnd('\')) })
  if ($add) { $parts += $dir }
  [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')
}

if ($Uninstall) {
  if (Test-Path $exe) {
    Write-Host 'Removing the global Git driver configuration (if any)...'
    & $exe uninstall --global | Out-Host
  }
  if (-not $NoPath) { Set-UserPath $bin $false }
  if (Test-Path $startMenu) { Remove-Item $startMenu -Force }
  if (Test-Path $Prefix) { Remove-Item -Recurse -Force $Prefix }
  Write-Host "BinaryGit removed from $Prefix. Repository .gitattributes files were left as they are."
  exit 0
}

# --- find Python 3.12+ -------------------------------------------------------
$python = $null
foreach ($cand in @(@('py', '-3'), @('python'), @('python3'))) {
  try {
    $v = & $cand[0] @($cand[1..9] | Where-Object { $_ }) -c 'import sys; print(*sys.version_info[:2], sep=chr(46))' 2>$null
    if ($LASTEXITCODE -eq 0 -and [version]$v -ge [version]'3.12') { $python = $cand; break }
  } catch { }
}
if (-not $python) {
  Write-Error 'Python 3.12 or newer is required (https://www.python.org/downloads/). Alternatively use the standalone binarygit-*-windows-x64.zip, which needs no Python.'
}

Write-Host "Installing BinaryGit into $Prefix ..."
New-Item -ItemType Directory -Force $Prefix, $bin | Out-Null
if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
  & $python[0] @($python[1..9] | Where-Object { $_ }) -m venv $venv
  if ($LASTEXITCODE -ne 0) { Write-Error 'Could not create the Python environment' }
}
$vpy = Join-Path $venv 'Scripts\python.exe'
& $vpy -m pip install --upgrade --quiet pip
$spec = $Source
if ($WithParquet) { $spec = "$Source[parquet]" }
& $vpy -m pip install --upgrade --quiet $spec
if ($LASTEXITCODE -ne 0) { Write-Error "pip could not install $spec" }

# a small launcher on the PATH (the venv itself stays off the PATH)
Set-Content -Path (Join-Path $bin 'binarygit.cmd') -Encoding ASCII -Value "@`"$exe`" %*"
if (-not $NoPath) { Set-UserPath $bin $true }
$env:Path = "$bin;$env:Path"

if ($ConfigureGit) {
  & $exe install --global --formats $Formats | Out-Host
}
if ($Shortcut) {
  $ws = New-Object -ComObject WScript.Shell
  $lnk = $ws.CreateShortcut($startMenu)
  $lnk.TargetPath = $exe
  $lnk.Arguments = 'serve'
  $lnk.Description = 'BinaryGit - diff and merge binary files'
  $lnk.Save()
}

& $exe --version | Out-Host
Write-Host ''
Write-Host 'Done. Open a new terminal, then:'
Write-Host '  binarygit serve                 # GUI in the browser'
if (-not $ConfigureGit) { Write-Host '  binarygit install               # inside a repository: enable the Git drivers there' }
Write-Host '  binarygit check                 # show the configuration'

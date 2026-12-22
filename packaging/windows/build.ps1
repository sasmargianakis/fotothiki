# Build Fotothiki-<version>-windows-x64-setup.exe on Windows (x64), plus its line in SHA256SUMS.
# Needs Python 3.13 (python or the py launcher) and Inno Setup 6. Run from anywhere:
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
# Packages are installed at the exact versions in packaging\constraints.txt. The build venv is
# FOTOTHIKI_BUILD_VENV or build\windows\venv; output goes to dist\ (FOTOTHIKI_DIST, FOTOTHIKI_WORK override).
$ErrorActionPreference = 'Stop'

function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)" } }

$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $Repo

$m = Select-String -Path 'src\fotothiki\__init__.py' -Pattern '^__version__ = "(.*)"$' | Select-Object -First 1
if (-not $m) { throw 'Could not read the version from src\fotothiki\__init__.py' }
$Version = $m.Matches[0].Groups[1].Value

$Venv = if ($env:FOTOTHIKI_BUILD_VENV) { $env:FOTOTHIKI_BUILD_VENV } else { Join-Path $Repo 'build\windows\venv' }
$Dist = if ($env:FOTOTHIKI_DIST) { $env:FOTOTHIKI_DIST } else { Join-Path $Repo 'dist' }
$Work = if ($env:FOTOTHIKI_WORK) { $env:FOTOTHIKI_WORK } else { Join-Path $Repo 'build\windows\work' }
$Py = Join-Path $Venv 'Scripts\python.exe'

if (-not (Test-Path $Py)) {
    if (Get-Command py -ErrorAction SilentlyContinue) { & py -3.13 -m venv $Venv }
    else { & python -m venv $Venv }
    Check 'Creating the build venv (Python 3.13 is needed)'
}
# (no double quotes inside: Windows PowerShell drops them on the way to a program)
$pyver = & $Py -c 'import sys; print(sys.version_info[0], sys.version_info[1], sep=chr(46))'
Check 'Running the build Python'
if ($pyver -ne '3.13') { throw "The build venv runs Python $pyver; Python 3.13 is needed (delete $Venv and retry)." }

& $Py scripts\fetch_models.py   # the face models are not in the repository; the app carries them
Check 'Fetching the face models'
& $Py -m pip install --quiet --upgrade pip
Check 'Upgrading pip'
& $Py -m pip install --quiet -c packaging\constraints.txt $Repo pyinstaller
Check 'Installing the project and PyInstaller'

# PyInstaller writes dist\fotothiki; start from a clean folder so no stale file is shipped
$App = Join-Path $Dist 'fotothiki'
if (Test-Path $App) { Remove-Item -Recurse -Force $App }
& $Py -m PyInstaller --noconfirm --distpath $Dist --workpath $Work packaging\fotothiki.spec
Check 'PyInstaller'

# The VC runtime is not installed by the installer: PyInstaller must have put it next to the exe.
if (-not (Test-Path (Join-Path $App 'fotothiki.exe'))) { throw "fotothiki.exe is missing from $App" }
$vc = Get-ChildItem -Path $App -Recurse -Filter 'vcruntime140.dll' -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $vc) { throw "vcruntime140.dll is not in $App; the installed app would need vc_redist" }

# Backup and Sync between computers need restic and Unison. Windows has no package manager that brings them,
# so the official builds go next to fotothiki.exe (core/restic.py and core/unison.py look there). Each download
# is checked against the checksum written here; a new version means a new checksum in this file.
$ResticVersion = '0.20.0'
$ResticSha = 'bba9061c3dce081701ab353ec8cb73a78be73b71a538aad560f2d1067602b7fe'
$UnisonVersion = '2.54.0'
$UnisonSha = '8e0c9070824dc7e3f207d54c8afdec1af55ac26af2740d0d5d7b6e00c44d5fab'
$Tools = Join-Path $Repo 'build\windows\tools'
New-Item -ItemType Directory -Force $Tools | Out-Null

function Fetch($url, $sha, $name) {
    $file = Join-Path $Tools $name
    if (-not (Test-Path $file) -or (Get-FileHash -Algorithm SHA256 -Path $file).Hash.ToLower() -ne $sha) {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -Uri $url -OutFile $file -UseBasicParsing
    }
    $got = (Get-FileHash -Algorithm SHA256 -Path $file).Hash.ToLower()
    if ($got -ne $sha) { Remove-Item -Force $file; throw "$name has checksum $got, expected $sha" }
    return $file
}

function Unpack($zip, $name) {
    $dir = Join-Path $Tools $name
    if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
    Expand-Archive -Path $zip -DestinationPath $dir
    return $dir
}

$zip = Fetch "https://github.com/restic/restic/releases/download/v$ResticVersion/restic_${ResticVersion}_windows_amd64.zip" $ResticSha "restic_${ResticVersion}_windows_amd64.zip"
$dir = Unpack $zip 'restic'
Copy-Item (Join-Path $dir "restic_${ResticVersion}_windows_amd64.exe") (Join-Path $App 'restic.exe')

$zip = Fetch "https://github.com/bcpierce00/unison/releases/download/v$UnisonVersion/unison-$UnisonVersion-windows-x86_64.zip" $UnisonSha "unison-$UnisonVersion-windows-x86_64.zip"
$dir = Unpack $zip 'unison'
$inner = Join-Path $dir "unison-$UnisonVersion-windows-x86_64"
Copy-Item (Join-Path $inner 'bin\unison.exe') (Join-Path $App 'unison.exe')
Copy-Item (Join-Path $inner 'LICENSE') (Join-Path $App 'unison-LICENSE.txt')
Copy-Item (Join-Path $PSScriptRoot 'THIRD-PARTY.txt') (Join-Path $App 'THIRD-PARTY.txt')

$out = & (Join-Path $App 'restic.exe') version
Check 'Starting the bundled restic.exe'
Write-Host "Bundled: $out"
$out = & (Join-Path $App 'unison.exe') -version
Check 'Starting the bundled unison.exe'
Write-Host "Bundled: $out"

# Inno Setup compiler
$Iscc = $null
$cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if ($cmd) { $Iscc = $cmd.Source }
if (-not $Iscc) {
    $dirs = @()
    if ($env:LOCALAPPDATA) { $dirs += (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6') }
    if (${env:ProgramFiles(x86)}) { $dirs += (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6') }
    if ($env:ProgramFiles) { $dirs += (Join-Path $env:ProgramFiles 'Inno Setup 6') }
    foreach ($d in $dirs) {
        $c = Join-Path $d 'ISCC.exe'
        if (Test-Path $c) { $Iscc = $c; break }
    }
}
if (-not $Iscc) { throw 'ISCC.exe (Inno Setup 6) not found: install it (winget install JRSoftware.InnoSetup) or add it to PATH.' }

$Name = "Fotothiki-$Version-windows-x64-setup.exe"
$Setup = Join-Path $Dist $Name
if (Test-Path $Setup) { Remove-Item -Force $Setup }
& $Iscc /Qp "/DAppVersion=$Version" "/DSourceDir=$App" "/DOutputDir=$Dist" packaging\windows\fotothiki.iss
Check 'Inno Setup'
if (-not (Test-Path $Setup)) { throw "Inno Setup did not produce $Setup" }

# SHA256SUMS next to the artifact: this build's line is replaced, other lines are kept.
# Format as sha256sum writes it: "<hash>  <name>", LF line ends, no BOM.
$Sums = Join-Path $Dist 'SHA256SUMS'
$lines = @()
if (Test-Path $Sums) { $lines = @(Get-Content -Path $Sums | Where-Object { $_ -and -not $_.EndsWith("  $Name") }) }
$hash = (Get-FileHash -Algorithm SHA256 -Path $Setup).Hash.ToLower()
$lines += "$hash  $Name"
[System.IO.File]::WriteAllText($Sums, (($lines -join "`n") + "`n"), (New-Object System.Text.UTF8Encoding($false)))

Write-Host "Built $Setup"
Write-Host "Checksum recorded in $Sums"
Write-Host ''
Write-Host 'The installer is not signed, so SmartScreen says "Windows protected your PC" the first time:'
Write-Host '  click "More info", then "Run anyway".'

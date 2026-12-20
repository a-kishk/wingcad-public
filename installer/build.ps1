# Builds the Windows installer: a copy of the Python running this script with wingcad[gui] installed
# into it, packed by Inno Setup into one setup .exe (STL only). -Full adds STEP export
# (wingcad[gui,step]: OpenCascade) and makes wingcad-setup-full-<version>.exe instead.
# Run by .github/workflows/installer.yml on a Windows runner; it also works locally with Python 3.12
# and Inno Setup 6 installed. At the end it prints how much each part takes (installer\sizes.py).
#
#   powershell -File installer\build.ps1 [-Python C:\path\to\python.exe] [-Work $env:TEMP\wingcad-installer] [-Version 0.1.0.7] [-Full]
#
# Everything is staged in -Work (outside the code folder); the setup .exe lands in <Work>\dist.
# -Version is the installer's version (shown in Settings > Apps); it defaults to pyproject.toml's.
param(
    [string]$Python = (Get-Command python).Source,
    [string]$Work = (Join-Path $env:TEMP 'wingcad-installer'),
    [string]$Version = '',
    [switch]$Full
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

function Run($exe) {
    & $exe @args
    if ($LASTEXITCODE) { throw "$exe $args failed with exit code $LASTEXITCODE" }
}

$pyhome = (& $Python -c "import sys; print(sys.base_prefix)").Trim()
# (PowerShell names are case-blind: $version is the -Version parameter)
if (-not $Version) {
    $Version = (& $Python -c "import tomllib; print(tomllib.load(open(r'$root\pyproject.toml', 'rb'))['project']['version'])").Trim()
}
Write-Output "Python $pyhome, wingcad $Version"

if (Test-Path $Work) { Remove-Item -Recurse -Force $Work }
$app = Join-Path $Work 'app'
$py = Join-Path $app 'python'
New-Item -ItemType Directory -Force $app | Out-Null

# A full CPython (unlike the embeddable zip it has tkinter); Windows Python finds its standard
# library next to python.exe, so the copy runs from wherever the installer puts it.
Copy-Item -Recurse $pyhome $py
# what a full Python carries that wingcad never uses (about 110 MB): its own setup .exe (GitHub's
# runner keeps one there), the help files, the standard library's test suite, and anything already
# pip-installed into it (the runner has pipx); pip itself stays until prune.py
Remove-Item -Recurse -Force "$py\Doc", "$py\Lib\test", "$py\python-*.exe", "$py\NEWS.txt" -ErrorAction SilentlyContinue
$preinstalled = & "$py\python.exe" -m pip list --format=freeze --exclude pip | ForEach-Object { ($_ -split '==')[0] }
if ($preinstalled) { Run "$py\python.exe" -m pip uninstall -y @preinstalled }
# pip builds a local folder in place (build\, *.egg-info), so it gets a copy of the source, and the
# python -c lines run in $Work so they import the installed wingcad, not the code folder's
$src = Join-Path $Work 'src'
New-Item -ItemType Directory -Force $src | Out-Null
Copy-Item -Recurse "$root\pyproject.toml", "$root\README.md", "$root\LICENSE", "$root\wingcad" $src
# which build this is, for wingcad --version, the About box, build.log and bug reports
$commit = if ($env:GITHUB_SHA) { $env:GITHUB_SHA.Substring(0, 7) } else { try { git -C $root rev-parse --short HEAD 2>$null } catch { '' } }
$info = @{ version = $Version; commit = "$commit" } | ConvertTo-Json -Compress
[IO.File]::WriteAllText("$src\wingcad\build_info.json", $info)  # UTF-8 without a BOM
Push-Location $Work
# pywin32 (solidworks) is small and lets either installer build SolidWorks parts where SolidWorks is installed
$extras = if ($Full) { 'gui,step,solidworks' } else { 'gui,solidworks' }
# the versions CI tests with (ci\constraints.txt), not whatever is newest on the day
Run "$py\python.exe" -m pip install --no-cache-dir --no-warn-script-location -c "$root\ci\constraints.txt" "$src[$extras]"
# pip's launchers in Scripts\ point at the build machine's path: the shortcut and wingcad.cmd use
# python -m instead (pip itself is pruned just below: nothing installs packages into the app)
Remove-Item -Recurse -Force "$py\Scripts"
# pip itself, test suites, demos, headers and the like: nothing the app runs (installer\prune.py lists them)
Run "$py\python.exe" "$PSScriptRoot\prune.py" $py
Run "$py\python.exe" -c "import tkinter, win32com.client, wingcad, wingcad.gui; tkinter.Tcl(); assert wingcad.step_available() == $(if ($Full) { 'True' } else { 'False' }); print('imports ok, STEP', wingcad.step_available()); print(wingcad.version_line()); assert wingcad.build_info()['version'] == '$Version'"

Run "$py\python.exe" -c @"
import io
from PIL import Image
from wingcad.desktop import icon_png
Image.open(io.BytesIO(icon_png(256))).save(r'$app\wingcad.ico', sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
"@
# wingcad's licence (setup shows it) and the licences of everything bundled with it
Copy-Item "$root\LICENSE" "$app\LICENSE.txt"
Run "$py\python.exe" "$PSScriptRoot\notices.py" "$app\THIRD-PARTY-NOTICES.txt"
Set-Content -Encoding ascii "$app\wingcad.cmd" '@"%~dp0python\python.exe" -m wingcad %*'
Copy-Item -Recurse "$root\examples" (Join-Path $Work 'examples')
Pop-Location

$iscc = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
if (-not (Test-Path $iscc)) {
    Run choco install innosetup -y --no-progress
}
$defines = @("/DAppVersion=$Version", "/DStage=$Work")
if ($Full) { $defines += '/DFull' }
Run $iscc /Q @defines "/O$Work\dist" "$PSScriptRoot\wingcad.iss"
$setup = Get-ChildItem "$Work\dist\*.exe"
Write-Output "built $($setup.FullName) ($([math]::Round($setup.Length / 1MB)) MB)"
Run "$py\python.exe" "$PSScriptRoot\sizes.py" $app $setup.FullName

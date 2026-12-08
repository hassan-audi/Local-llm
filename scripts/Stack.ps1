[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Start', 'Restart', 'Terminate')][string]$Action,
    [ValidateSet('Full', 'Daily')][string]$Profile,
    [switch]$SkipUpdate,
    [switch]$SourceUpdate,
    [switch]$Lan,
    [switch]$LanHttp,
    [switch]$NoLan
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $root 'runtime'
$venv = Join-Path $runtime 'python'
$python = Join-Path $venv 'Scripts\python.exe'

if ($Action -eq 'Terminate' -and !(Test-Path -LiteralPath (Join-Path $runtime 'stack/state.json'))) {
    Write-Host 'The repository-managed stack is stopped.'
    exit 0
}

if (!(Test-Path -LiteralPath $python)) {
    $installed = Get-Command python.exe -ErrorAction SilentlyContinue | Where-Object Source -NotMatch '\\WindowsApps\\'
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    $pythonSource = if ($installed) { $installed.Source } elseif ($launcher) { $launcher.Source }
    if (!$pythonSource) {
        $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
        if (!$winget) { throw 'Install Windows App Installer or Python 3.10 or newer, then run start-app.bat again.' }
        & $winget.Source install --id Python.Python.3.12 --exact --source winget --scope user --silent --disable-interactivity
        if ($LASTEXITCODE -ne 0) { throw "Python installation failed with exit code $LASTEXITCODE." }
        $pythonSource = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
    }
    & $pythonSource -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10 or newer is required"'
    if ($LASTEXITCODE -ne 0) { throw 'The selected Python could not run the stack.' }
    & $pythonSource -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the local Python environment.' }
}

if ($Action -ne 'Terminate') {
    $requirements = Join-Path $root 'requirements.txt'
    $stamp = Join-Path $venv 'requirements.sha256'
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $checksum = [BitConverter]::ToString($hash.ComputeHash([IO.File]::ReadAllBytes($requirements))).Replace('-', '')
    } finally { $hash.Dispose() }
    if (!(Test-Path -LiteralPath $stamp) -or (Get-Content -LiteralPath $stamp -Raw).Trim() -ne $checksum) {
        & $python -m pip install --disable-pip-version-check -r $requirements
        if ($LASTEXITCODE -ne 0) { throw 'Could not install Python dependencies.' }
        Set-Content -LiteralPath $stamp -Value $checksum -Encoding ASCII
    }
}

$argsForStack = @($Action.ToLowerInvariant())
if ($Profile) { $argsForStack += '--profile', $Profile.ToLowerInvariant() }
if ($SkipUpdate -or ($Action -eq 'Restart' -and !$SourceUpdate)) { $argsForStack += '--skip-update' }
if ($SourceUpdate) { $argsForStack += '--source-update' }
if ($Lan) { $argsForStack += '--lan' }
if ($LanHttp) { $argsForStack += '--lan-http' }
if ($NoLan) { $argsForStack += '--no-lan' }
& $python (Join-Path $PSScriptRoot 'stack.py') @argsForStack
exit $LASTEXITCODE

[CmdletBinding()]
param(
    [string]$Profile = 'Full',
    [ValidateRange(1024, 65535)][int]$Port = 8080,
    [switch]$FlagDriverPolicy
)

$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot 'runtime/python/Scripts/python.exe'
if (!(Test-Path -LiteralPath $python)) { $python = (Get-Command python.exe -ErrorAction Stop).Source }
$selected = @{'Full' = 'full-iq4-q4'; 'Daily' = 'daily-iq4-q8-264k-mtp3'}
if ($selected.ContainsKey($Profile)) { $Profile = $selected[$Profile] }
$flags = @('serve', $Profile, '--port', $Port, '--sync-opencode')
if ($FlagDriverPolicy) { $flags += '--flag-driver-policy' }
& $python (Join-Path $PSScriptRoot 'scripts/llama_stack.py') @flags
exit $LASTEXITCODE

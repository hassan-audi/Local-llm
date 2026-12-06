[CmdletBinding()]
param([switch]$Apply)

$ErrorActionPreference = 'Stop'
$python = (Get-Command python.exe -ErrorAction Stop).Source
$policy = Join-Path $PSScriptRoot 'scripts/nvidia_policy.py'
$server = Join-Path $PSScriptRoot 'runtime/llama.cpp/llama-server.exe'
if ($Apply) {
    & $python $policy $server --enforce
} else {
    & $python $policy $server
}
exit $LASTEXITCODE

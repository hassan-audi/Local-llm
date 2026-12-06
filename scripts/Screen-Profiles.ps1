[CmdletBinding()]
param([ValidateRange(1024, 65535)][int]$Port = 8080)

$python = (Get-Command python.exe -ErrorAction Stop).Source
$bench = Join-Path $PSScriptRoot 'llama_stack.py'
$profiles = @(
    'daily-xl-f16',
    'daily-xl-q8-264k',
    'daily-iq4-q8-264k-mtp1',
    'daily-iq4-q8-264k-mtp3',
    'full-iq4-q4-mtp1',
    'full-iq4-q4-mtp3',
    'full-iq4-q4-mtp3-copy',
    'full-iq4-q8k-q4v',
    'full-iq4-q8-cpu4',
    'full-xl-q8-cpu4',
    'full-xl-q4-cpu6'
)

foreach ($profile in $profiles) {
    & $python -u $bench bench $profile --port $Port --depths 32768 --flag-driver-policy
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Screening profile $profile exited with code $LASTEXITCODE. Its run directory contains the evidence."
    }
}

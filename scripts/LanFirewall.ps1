param([string]$Address, [string]$Subnet, [string]$Interface, [int]$Port, [string]$Rule, [string]$Program, [switch]$Apply)
$ErrorActionPreference = 'Stop'
$env:PSModulePath = "$PSHOME\Modules;$env:PSModulePath"
$privateProfile = Get-NetFirewallProfile -Name Private -PolicyStore ActiveStore
if ("$($privateProfile.Enabled)" -ne 'True' -or "$($privateProfile.DefaultInboundAction)" -eq 'Allow') {
    throw 'LAN mode requires an enabled Private firewall profile with inbound traffic blocked by default.'
}
if ($Apply) {
    $old = Get-NetFirewallRule -Name $Rule -ErrorAction SilentlyContinue
    if ($old) { Remove-NetFirewallRule -Name $Rule }
    New-NetFirewallRule -Name $Rule -DisplayName 'Local Qwen OpenCode HTTPS' -Direction Inbound -Action Allow `
        -Enabled True -Profile Private -Protocol TCP -LocalAddress $Address -RemoteAddress $Subnet `
        -LocalPort $Port -InterfaceAlias $Interface -Program $Program -EdgeTraversalPolicy Block | Out-Null
}
$entry = Get-NetFirewallRule -Name $Rule -PolicyStore ActiveStore -ErrorAction SilentlyContinue
if (!$entry) { exit 2 }
$ports = $entry | Get-NetFirewallPortFilter
$addresses = $entry | Get-NetFirewallAddressFilter
$adapter = $entry | Get-NetFirewallInterfaceFilter
$app = $entry | Get-NetFirewallApplicationFilter
if ("$($entry.Profile)" -ne 'Private' -or "$($entry.Direction)" -ne 'Inbound' -or "$($entry.Action)" -ne 'Allow' -or
    "$($entry.Enabled)" -ne 'True' -or "$($entry.EdgeTraversalPolicy)" -ne 'Block' -or
    "$($ports.Protocol)" -ne 'TCP' -or "$($ports.LocalPort)" -ne "$Port" -or
    "$($addresses.LocalAddress)" -ne $Address -or "$($addresses.RemoteAddress)" -ne $Subnet -or
    "$($adapter.InterfaceAlias)" -ne $Interface -or "$($app.Program)" -ne $Program) { exit 2 }

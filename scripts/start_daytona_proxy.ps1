param(
    [string]$HostAddress = "0.0.0.0",
    [int]$Port = 18080,
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$proxyScript = Join-Path $scriptDir "host_connect_proxy.py"

if (-not (Test-Path -LiteralPath $proxyScript)) {
    throw "Proxy script not found: $proxyScript"
}

$existing = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Daytona CONNECT proxy already listening on port $Port."
    return
}

Start-Process `
    -FilePath $Python `
    -ArgumentList @($proxyScript, "--host", $HostAddress, "--port", "$Port") `
    -WindowStyle Hidden

Start-Sleep -Seconds 1
$started = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if (-not $started) {
    throw "Failed to start Daytona CONNECT proxy on port $Port."
}

Write-Host "Daytona CONNECT proxy started on $HostAddress`:$Port."

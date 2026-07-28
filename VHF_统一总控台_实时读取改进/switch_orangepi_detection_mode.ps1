[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Normal", "Demo")]
    [string]$Mode,

    [string]$PrimaryHost = "192.168.50.2",
    [string]$FallbackHost = "192.168.177.170",
    [string]$UserName = "orangepi",
    [string]$Password = "orangepi",
    [string]$WinScpPath = "D:\WinSCP\WinSCP.com",
    [string]$RemoteProject = "/home/orangepi/vhf_realtime_control_center_20260707"
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$envPath = Join-Path $projectRoot "scripts\realtime_monitor.env"

if (-not (Test-Path -LiteralPath $envPath)) {
    Write-Host "Local environment file not found: $envPath" -ForegroundColor Red
    exit 1
}
if (-not (Test-Path -LiteralPath $WinScpPath)) {
    Write-Host "WinSCP command-line program not found: $WinScpPath" -ForegroundColor Red
    exit 1
}

$backupDir = Join-Path $projectRoot "mode_switch_backups"
[System.IO.Directory]::CreateDirectory($backupDir) | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$backupPath = Join-Path $backupDir "realtime_monitor_${stamp}_${Mode}.env"
Copy-Item -LiteralPath $envPath -Destination $backupPath

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$content = [System.IO.File]::ReadAllText($envPath, $utf8NoBom)

function Set-EnvironmentValue {
    param(
        [string]$Text,
        [string]$Name,
        [string]$Value
    )

    $pattern = "(?m)^" + [regex]::Escape($Name) + "=.*$"
    $replacement = "$Name=$Value"
    if ([regex]::IsMatch($Text, $pattern)) {
        return [regex]::Replace($Text, $pattern, $replacement)
    }
    return $Text.TrimEnd("`r", "`n") + "`r`n" + $replacement + "`r`n"
}

$content = Set-EnvironmentValue -Text $content -Name "TEST_FORCE_BAD_IQ_FILES" -Value "0"
if ($Mode -eq "Demo") {
    $content = Set-EnvironmentValue -Text $content -Name "TEST_FORCE_WINDOW_PATTERN" -Value "BAD,NORMAL,BAD,NORMAL,BAD"
} else {
    $content = Set-EnvironmentValue -Text $content -Name "TEST_FORCE_WINDOW_PATTERN" -Value ""
}
[System.IO.File]::WriteAllText($envPath, $content, $utf8NoBom)

$remoteEnv = "$RemoteProject/scripts/realtime_monitor.env"
$remoteRestart = "$RemoteProject/scripts/restart_all_services.sh"
$hosts = @($PrimaryHost, $FallbackHost) |
    Where-Object { $_ } |
    Select-Object -Unique

foreach ($hostAddress in $hosts) {
    Write-Host "Trying Orange Pi: $hostAddress"
    $commands = @(
        "/timeout=300",
        "/ini=nul",
        "/command",
        "open sftp://${UserName}:${Password}@${hostAddress}/ -hostkey=*",
        "put `"$envPath`" `"$remoteEnv`"",
        "call sh '$remoteRestart'",
        "call grep '^TEST_FORCE_' '$remoteEnv'",
        "exit"
    )

    $output = & $WinScpPath @commands 2>&1
    $exitCode = $LASTEXITCODE
    $output | ForEach-Object { Write-Host "$_" }

    if ($exitCode -eq 0) {
        Write-Host ""
        Write-Host "Mode: $Mode"
        Write-Host "Local backup: $backupPath"
        Write-Host "Orange Pi host: $hostAddress"
        exit 0
    }

    Write-Host "Mode switch failed on $hostAddress." -ForegroundColor Yellow
    Write-Host ""
}

Write-Host "Could not update either Orange Pi address." -ForegroundColor Red
Write-Host "The local env was changed, and its previous version is backed up at:"
Write-Host $backupPath
exit 1

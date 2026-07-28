[CmdletBinding()]
param(
    [string]$PrimaryHost = "192.168.50.2",
    [string]$FallbackHost = "192.168.177.170",
    [string]$UserName = "orangepi",
    [string]$Password = "orangepi",
    [string]$WinScpPath = "D:\WinSCP\WinSCP.com"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $WinScpPath)) {
    Write-Host "WinSCP command-line program not found: $WinScpPath" -ForegroundColor Red
    exit 1
}

function Invoke-WinScpCommand {
    param(
        [string]$HostAddress,
        [string[]]$RemoteCommands
    )

    $arguments = @(
        "/timeout=20",
        "/ini=nul",
        "/command",
        "open sftp://${UserName}:${Password}@${HostAddress}/ -hostkey=*"
    )
    $arguments += $RemoteCommands
    $arguments += "exit"

    $output = & $WinScpPath @arguments 2>&1
    return [pscustomobject]@{
        ExitCode = $LASTEXITCODE
        Output = @($output)
    }
}

function Sync-OrangePiTime {
    param([string]$HostAddress)

    Write-Host "Trying Orange Pi: $HostAddress"

    # Add one second to compensate for the short command transmission delay.
    $targetEpoch = [DateTimeOffset]::Now.ToUnixTimeSeconds() + 1
    $passwordLine = "printf '${Password}\n'"
    $syncCommands = @(
        "call $passwordLine | sudo -S -p '' timedatectl set-timezone Asia/Shanghai",
        "call $passwordLine | sudo -S -p '' date -s '@$targetEpoch'",
        "call $passwordLine | sudo -S -p '' hwclock --systohc 2>/dev/null || true"
    )

    $syncResult = Invoke-WinScpCommand -HostAddress $HostAddress -RemoteCommands $syncCommands
    if ($syncResult.ExitCode -ne 0) {
        Write-Host "Connection or time synchronization failed: $HostAddress" -ForegroundColor Yellow
        return $false
    }

    $verifyResult = Invoke-WinScpCommand -HostAddress $HostAddress -RemoteCommands @(
        "call date '+REMOTE_TIME=%Y-%m-%d %H:%M:%S %z'",
        "call date '+REMOTE_EPOCH=%s'"
    )
    if ($verifyResult.ExitCode -ne 0) {
        Write-Host "Time was set, but verification failed." -ForegroundColor Yellow
        return $false
    }

    $remoteTimeLine = $verifyResult.Output |
        Where-Object { "$_" -match "^REMOTE_TIME=" } |
        Select-Object -Last 1
    $remoteEpochLine = $verifyResult.Output |
        Where-Object { "$_" -match "^REMOTE_EPOCH=" } |
        Select-Object -Last 1

    if (-not $remoteEpochLine) {
        Write-Host "Could not parse the Orange Pi time." -ForegroundColor Yellow
        return $false
    }

    $remoteEpoch = [int64](("$remoteEpochLine" -split "=", 2)[1])
    $windowsEpoch = [DateTimeOffset]::Now.ToUnixTimeSeconds()
    $difference = [math]::Abs($windowsEpoch - $remoteEpoch)

    Write-Host ""
    Write-Host ("Windows time:  {0}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss zzz"))
    if ($remoteTimeLine) {
        Write-Host ("Orange Pi time: {0}" -f (("$remoteTimeLine" -split "=", 2)[1]))
    }
    Write-Host "Difference:     $difference second(s)"
    Write-Host "Host:           $HostAddress"

    return $difference -le 3
}

$hosts = @($PrimaryHost, $FallbackHost) |
    Where-Object { $_ } |
    Select-Object -Unique

foreach ($hostAddress in $hosts) {
    if (Sync-OrangePiTime -HostAddress $hostAddress) {
        exit 0
    }
    Write-Host ""
}

exit 1

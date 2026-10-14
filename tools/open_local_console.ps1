param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$ipkvmRelay = Join-Path $PSScriptRoot 'local_console.py'
$ipkvmPython = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
if (!(Test-Path -LiteralPath $ipkvmPython)) {
    $ipkvmPython = (Get-Command python.exe -ErrorAction Stop).Source
}
$ipkvmListener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8091 -State Listen -ErrorAction SilentlyContinue
if ($ipkvmListener) {
    $ipkvmProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $($ipkvmListener.OwningProcess)"
    if (!$ipkvmProcess.CommandLine.Contains($ipkvmRelay)) {
        throw 'Port 8091 is occupied by another application.'
    }
    $ipkvmRelayPid = $ipkvmProcess.ProcessId
} else {
    $ipkvmArguments = @('-u', ('"{0}"' -f $ipkvmRelay), '--local-port', '8091')
    $ipkvmProcess = Start-Process -FilePath $ipkvmPython -ArgumentList $ipkvmArguments -WindowStyle Hidden -PassThru
    $ipkvmRelayPid = $ipkvmProcess.Id
    for ($ipkvmAttempt = 0; $ipkvmAttempt -lt 20; $ipkvmAttempt++) {
        Start-Sleep -Milliseconds 100
        if (Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8091 -State Listen -ErrorAction SilentlyContinue) { break }
    }
    if (!(Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8091 -State Listen -ErrorAction SilentlyContinue)) {
        throw 'Local IPKVM entry failed to start.'
    }
}
Write-Output 'IPKVM local entry: http://127.0.0.1:8091/'
Write-Output "Stop local entry: Stop-Process -Id $ipkvmRelayPid"
if (!$NoBrowser) { Start-Process 'http://127.0.0.1:8091/' }

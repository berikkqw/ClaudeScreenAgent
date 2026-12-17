# ClaudeScreenAgent launcher for unreliable USB sticks.
# Rebuilds ClaudeScreenAgent.exe on this computer from 1 MB chunks (two copies a/b,
# SHA-256 checked, re-read on error) and starts it. Windows PowerShell 5.1 compatible.
$ErrorActionPreference = 'Stop'
$app   = $PSScriptRoot                      # ...\ClaudeScreenAgent\app
$flash = Split-Path -Parent $app            # ...\ClaudeScreenAgent
$local = Join-Path $env:LOCALAPPDATA 'ClaudeScreenAgent\app'

$logDir = Join-Path $flash 'data\logs'
try { New-Item -ItemType Directory -Force -Path $logDir | Out-Null } catch {}
$log = Join-Path $logDir ("launcher-" + $env:COMPUTERNAME + ".log")
$tmpLog = Join-Path $env:TEMP 'ClaudeScreenAgent-launcher.log'
function Log([string]$m) {
    $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $m
    Write-Host $m
    try { Add-Content -Path $log -Value $line -Encoding UTF8 } catch {}
    try { Add-Content -Path $tmpLog -Value $line -Encoding UTF8 } catch {}
}
function Fail([string]$m) {
    Log ("FAIL: " + $m)
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show($m + "`n`nLog: " + $log + "`n" + $tmpLog, 'Claude Screen Agent') | Out-Null
    exit 1
}

$sha = [System.Security.Cryptography.SHA256]::Create()
function Get-BytesSha([byte[]]$b) { ([BitConverter]::ToString($sha.ComputeHash($b)) -replace '-', '').ToLower() }
function Get-FileSha([string]$p) { (Get-FileHash -Path $p -Algorithm SHA256).Hash.ToLower() }

try {
    Log ("start flash=" + $flash + " os=" + [Environment]::OSVersion.VersionString + " ps=" + $PSVersionTable.PSVersion)

    # 1) manifest (self-checked, two copies, retries)
    $m = $null
    for ($t = 0; ($t -lt 20) -and (-not $m); $t++) {
        foreach ($c in @('a', 'b')) {
            try {
                $raw  = [IO.File]::ReadAllBytes((Join-Path $app "$c\manifest.json"))
                $want = ([IO.File]::ReadAllText((Join-Path $app "$c\manifest.sha256"))).Trim().ToLower()
                if ((Get-BytesSha $raw) -eq $want) {
                    $m = [Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json
                    break
                } else { Log "manifest $c hash mismatch" }
            } catch { Log ("manifest $c error: " + $_.Exception.Message) }
        }
        if (-not $m) { Start-Sleep -Milliseconds 300 }
    }
    if (-not $m) { Fail 'Cannot read app\manifest.json from the USB stick.' }

    New-Item -ItemType Directory -Force -Path $local | Out-Null
    $dst = Join-Path $local ("ClaudeScreenAgent-" + $m.sha256.Substring(0, 10) + ".exe")

    # 2) build the local copy if missing or wrong
    $ok = (Test-Path $dst) -and ((Get-FileSha $dst) -eq $m.sha256)
    if (-not $ok) {
        $tmp = "$dst.part"
        Write-Host 'Preparing the program on this computer...'
        $fs = [IO.File]::Create($tmp)
        try {
            foreach ($ch in $m.chunks) {
                $data = $null
                for ($t = 0; ($t -lt 30) -and (-not $data); $t++) {
                    foreach ($c in @('a', 'b')) {
                        try {
                            $b = [IO.File]::ReadAllBytes((Join-Path $app "$c\$($ch.name)"))
                            if ((Get-BytesSha $b) -eq $ch.sha) { $data = $b; break }
                        } catch {}
                    }
                    if (-not $data) { Start-Sleep -Milliseconds (100 * ($t + 1)) }
                }
                if (-not $data) { throw ("chunk " + $ch.name + " is damaged in both copies") }
                $fs.Write($data, 0, $data.Length)
            }
        } finally { $fs.Close() }
        if ((Get-FileSha $tmp) -ne $m.sha256) { Remove-Item -Force $tmp; Fail 'Rebuilt program does not match the original. Try again.' }
        Move-Item -Force $tmp $dst
        Log "copied OK"
        Get-ChildItem -Path $local -Filter 'ClaudeScreenAgent*' | Where-Object { $_.FullName -ne $dst } |
            ForEach-Object { try { Remove-Item -Force $_.FullName } catch {} }
    }

    # 3) start it; the program reads settings and the Claude login from the USB stick
    $env:CSA_APP_DIR = $flash
    Start-Process -FilePath $dst -WorkingDirectory $flash
    Log "launched $dst"
    Write-Host ''
    Write-Host 'OK. Look for the AI icon near the clock. Ctrl+Shift+Space = analyze screen.'
    Start-Sleep -Seconds 3
} catch {
    Fail ("Start error: " + $_.Exception.Message)
}

#requires -Version 5.1
<#
.SYNOPSIS
  Starts the development broker, edge agent and API server with rotating logs.
.DESCRIPTION
  Compatible with Windows PowerShell 5.1. Generated configs/data/logs are kept
  under deploy/local-data by default. The dev broker is intentionally anonymous
  and loopback-only; do not expose it as the production MQTT service.
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File deploy\run-local.ps1 -BrokerPort 18883 -ServerPort 18080
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 65535)][int]$BrokerPort = 0,
    [ValidateRange(1, 65535)][int]$ServerPort = 0,
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Site = 'gh01',
    [ValidateRange(1, 100)][int]$MaxLogMB = 5,
    [string]$PythonCommand = '',
    [string]$DataRoot = '',
    [string]$LogRoot = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $LogRoot) { $LogRoot = Join-Path $PSScriptRoot 'logs' }
$LogDir = [IO.Path]::GetFullPath($LogRoot)
if (-not $DataRoot) { $DataRoot = Join-Path $PSScriptRoot 'local-data' }
$DataRoot = [IO.Path]::GetFullPath($DataRoot)
New-Item -ItemType Directory -Force -Path $DataRoot, $LogDir | Out-Null

if ($BrokerPort -eq 0) {
    if ($env:MQTT_PORT) { $BrokerPort = [int]$env:MQTT_PORT } else { $BrokerPort = 1883 }
}
if ($ServerPort -eq 0) {
    if ($env:WEB_PORT) { $ServerPort = [int]$env:WEB_PORT } else { $ServerPort = 8080 }
}
if ($BrokerPort -eq $ServerPort) { throw 'BrokerPort and ServerPort must differ.' }
if ($env:LOG_MAX_MB) { $MaxLogMB = [int]$env:LOG_MAX_MB }
if ($MaxLogMB -lt 1) { throw 'MaxLogMB must be at least 1.' }

function Resolve-Executable([string]$Command, [string]$Fallback) {
    if ($Command) {
        $found = Get-Command $Command -ErrorAction Stop
        return $found.Source
    }
    if ($Fallback) {
        $candidate = Join-Path $Root $Fallback
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    $found = Get-Command 'python' -CommandType Application -ErrorAction Stop
    return $found.Source
}

$PythonPath = Resolve-Executable $PythonCommand '.venv\Scripts\python.exe'
$NodeCommand = Get-Command 'node' -CommandType Application -ErrorAction Stop
$NodePath = $NodeCommand.Source
& $PythonPath -c "import fastapi,uvicorn,paho.mqtt.client,yaml" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "Python dependencies missing. Create .venv and run: $PythonPath -m pip install -r server/requirements.txt"
}

function Test-PortFree([int]$Port) {
    $listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Any, $Port)
    try {
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($listener.Server.IsBound) { $listener.Stop() }
    }
}
if (-not (Test-PortFree $BrokerPort)) { throw "Broker port $BrokerPort is already in use." }
if (-not (Test-PortFree $ServerPort)) { throw "Server port $ServerPort is already in use." }

$ServerConfig = Join-Path $DataRoot 'server.yaml'
$EdgeConfig = Join-Path $DataRoot 'edge.yaml'
$RulesPath = Join-Path $DataRoot 'rules.json'
$PrepareScript = Join-Path $DataRoot 'prepare-config.py'
$prepareCode = @'
import json
import shutil
import sys
from pathlib import Path
import yaml

root, data, site, broker_port = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
data.mkdir(parents=True, exist_ok=True)
edge_path = data / "edge.yaml"
if edge_path.exists():
    edge = yaml.safe_load(edge_path.read_text(encoding="utf-8")) or {}
else:
    with (root / "edge/config.yaml").open(encoding="utf-8") as handle:
        edge = yaml.safe_load(handle) or {}
edge["site"] = site
edge["broker"] = {"host": "127.0.0.1", "port": broker_port, "username": "", "password": ""}
edge["agent"]["db_path"] = str(data / "edge_buffer.db")
edge["rules"] = str(data / "rules.json")
edge_path.write_text(yaml.safe_dump(edge, allow_unicode=True, sort_keys=False), encoding="utf-8")
rules_path = data / "rules.json"
if not rules_path.exists():
    shutil.copyfile(str(root / "edge/rules/default_rules.json"), str(rules_path))
server_path = data / "server.yaml"
if server_path.exists():
    server = yaml.safe_load(server_path.read_text(encoding="utf-8")) or {}
else:
    with (root / "server/config.yaml").open(encoding="utf-8") as handle:
        server = yaml.safe_load(handle) or {}
server["site"] = site
server["broker"] = {"host": "127.0.0.1", "port": broker_port, "username": "", "password": ""}
server["db_path"] = str(data / "server.db")
server["rules_path"] = str(data / "rules.json")
server["wecom_webhook"] = ""
server["auth"] = {"tokens": {}}
(data / "server.yaml").write_text(yaml.safe_dump(server, allow_unicode=True, sort_keys=False), encoding="utf-8")
'@
[IO.File]::WriteAllText($PrepareScript, $prepareCode, (New-Object Text.UTF8Encoding($false)))
& $PythonPath $PrepareScript $Root $DataRoot $Site $BrokerPort
if ($LASTEXITCODE -ne 0) { throw 'Failed to generate local runtime configuration.' }

$script:LogLocks = @{}
$script:Utf8 = New-Object Text.UTF8Encoding($false)
$script:LogLimitBytes = $MaxLogMB * 1MB
function Write-AppLog([string]$Component, [string]$Line) {
    if ($null -eq $Line) { return }
    if (-not $script:LogLocks.ContainsKey($Component)) {
        $script:LogLocks[$Component] = New-Object object
    }
    $lock = $script:LogLocks[$Component]
    [Threading.Monitor]::Enter($lock)
    try {
        $path = Join-Path $LogDir ($Component + '.log')
        if ((Test-Path -LiteralPath $path) -and ((Get-Item -LiteralPath $path).Length -ge $script:LogLimitBytes)) {
            $second = $path + '.2'
            $first = $path + '.1'
            if (Test-Path -LiteralPath $second) { Remove-Item -LiteralPath $second -Force }
            if (Test-Path -LiteralPath $first) { Move-Item -LiteralPath $first -Destination $second -Force }
            Move-Item -LiteralPath $path -Destination $first -Force
        }
        $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss.fff'
        [IO.File]::AppendAllText($path, ("{0} [{1}] {2}`r`n" -f $stamp, $Component, $Line), $script:Utf8)
    } finally {
        [Threading.Monitor]::Exit($lock)
    }
}

function ConvertTo-NativeArgument([string]$Value) {
    if ($Value -notmatch '[\s"]') { return $Value }
    return '"' + $Value.Replace('"', '\"') + '"'
}
function Join-Arguments([string[]]$Values) {
    return (($Values | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' ')
}

$script:Children = @()
function Start-Child([string]$Name, [string]$FileName, [string[]]$Arguments, [hashtable]$Environment) {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $FileName
    $info.Arguments = Join-Arguments $Arguments
    $info.WorkingDirectory = $Root
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    foreach ($entry in $Environment.GetEnumerator()) {
        $info.EnvironmentVariables[$entry.Key] = [string]$entry.Value
    }
    # 开发 broker 不认证；不继承宿主的 token 意外开启 live 页认证。
    $info.EnvironmentVariables.Remove('ADMIN_TOKEN')
    $info.EnvironmentVariables.Remove('GUEST_TOKEN')
    $process = New-Object Diagnostics.Process
    $process.StartInfo = $info
    $component = $Name
    try {
        if (-not $process.Start()) { throw "$Name failed to start." }
        $process.add_OutputDataReceived([System.Diagnostics.DataReceivedEventHandler]{
            param($sender, $eventArgs)
            if ($null -ne $eventArgs.Data) { Write-AppLog $component $eventArgs.Data }
        })
        $process.add_ErrorDataReceived([System.Diagnostics.DataReceivedEventHandler]{
            param($sender, $eventArgs)
            if ($null -ne $eventArgs.Data) { Write-AppLog $component $eventArgs.Data }
        })
        $process.BeginOutputReadLine()
        $process.BeginErrorReadLine()
    } catch {
        if (-not $process.HasExited) { $process.Kill() }
        $process.Dispose()
        throw
    }
    $script:Children += [pscustomobject]@{ Name = $Name; Process = $process }
    Write-AppLog $Name ("started pid={0} command={1} {2}" -f $process.Id, $FileName, $info.Arguments)
    return $process
}

function Wait-Tcp([int]$Port, [int]$TimeoutSeconds = 20) {
    $end = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $end) {
        $client = New-Object Net.Sockets.TcpClient
        try {
            $client.Connect('127.0.0.1', $Port)
            return $true
        } catch {
            Start-Sleep -Milliseconds 200
        } finally {
            $client.Dispose()
        }
    }
    return $false
}
function Wait-ServerHealth([int]$TimeoutSeconds = 40) {
    $uri = "http://127.0.0.1:$ServerPort/api/health"
    $end = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $end) {
        try {
            $health = Invoke-RestMethod -Uri $uri -UseBasicParsing -TimeoutSec 3
            if ($health.ok -and $health.db -eq 'ok' -and $health.mqtt -eq 'up') { return $health }
        } catch {
            # Startup is allowed to be temporarily unavailable; the deadline still applies.
        }
        Start-Sleep -Milliseconds 300
    }
    throw "Server health check timed out: $uri"
}
function Wait-AgentTelemetry([int]$TimeoutSeconds = 25) {
    $uri = "http://127.0.0.1:$ServerPort/api/overview"
    $end = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $end) {
        try {
            $overview = Invoke-RestMethod -Uri $uri -UseBasicParsing -TimeoutSec 3
            if ($overview.envTs) { return $overview }
        } catch {
            # Retry until the edge MQTT loop publishes its first telemetry packet.
        }
        Start-Sleep -Milliseconds 300
    }
    throw 'Agent telemetry health check timed out.'
}

$baseEnvironment = @{
    PYTHONIOENCODING = 'utf-8'
    PYTHONUTF8 = '1'
    PYTHONDONTWRITEBYTECODE = '1'
}
try {
    Write-Host "Root: $Root" -ForegroundColor Cyan
    Write-Host "Data: $DataRoot" -ForegroundColor Cyan
    Write-Host "Logs: $LogDir (rotate at $MaxLogMB MiB, keep 2)" -ForegroundColor Cyan
    $broker = Start-Child 'broker' $NodePath @('tools/dev_broker.mjs') @{ MQTT_PORT = "$BrokerPort" }
    if (-not (Wait-Tcp $BrokerPort)) { throw "Broker failed to listen on $BrokerPort." }

    $serverEnv = $baseEnvironment.Clone()
    $serverEnv['SITE'] = $Site
    $serverEnv['P2_CONFIG'] = $ServerConfig
    $serverEnv['P2_DB_PATH'] = Join-Path $DataRoot 'server.db'
    $serverEnv['P2_RULES_PATH'] = $RulesPath
    $serverEnv['MQTT_HOST'] = '127.0.0.1'
    $serverEnv['MQTT_PORT'] = "$BrokerPort"
    $serverEnv['MQTT_USERNAME'] = ''
    $serverEnv['MQTT_PASSWORD'] = ''
    $serverEnv['WECOM_WEBHOOK'] = ''
    $server = Start-Child 'server' $PythonPath @(
        '-m', 'uvicorn', 'server.app:app', '--host', '127.0.0.1', '--port', "$ServerPort"
    ) $serverEnv
    Wait-ServerHealth | Out-Null

    $agent = Start-Child 'edge' $PythonPath @('edge/agent.py', '--config', $EdgeConfig) $baseEnvironment
    $overview = Wait-AgentTelemetry
    Write-Host ("READY broker=127.0.0.1:{0} server=http://127.0.0.1:{1} live=http://127.0.0.1:{1}/?source=live envTs={2}" -f $BrokerPort, $ServerPort, $overview.envTs) -ForegroundColor Green
    Write-Host 'Press Ctrl+C to stop all three processes.' -ForegroundColor Yellow

    while ($true) {
        Start-Sleep -Seconds 2
        foreach ($child in $script:Children) {
            if ($child.Process.HasExited) {
                throw ("{0} exited unexpectedly with code {1}; see {2}\{0}.log" -f $child.Name, $child.Process.ExitCode, $LogDir)
            }
        }
        # Also enforces rotation when a process is silent and emits no log lines.
        foreach ($name in @('broker', 'server', 'edge')) { Write-AppLog $name '' }
    }
} catch {
    Write-Error $_
    exit 1
} finally {
    for ($index = $script:Children.Count - 1; $index -ge 0; $index--) {
        $child = $script:Children[$index]
        try {
            if (-not $child.Process.HasExited) {
                Write-AppLog $child.Name 'stopping local supervisor child'
                $child.Process.Kill()
                $child.Process.WaitForExit(5000) | Out-Null
            }
        } catch {
            Write-AppLog $child.Name ("stop warning: {0}" -f $_.Exception.Message)
        } finally {
            $child.Process.Dispose()
        }
    }
}

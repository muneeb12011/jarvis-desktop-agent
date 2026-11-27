<#
.SYNOPSIS
  Measures how much CPU and memory Jarvis uses on this PC.

.DESCRIPTION
  Run it while Jarvis is open. It samples the HUD (the Electron window and its helper processes) and the
  Python backend, then prints average and peak CPU (as a percentage of the WHOLE machine) and memory.
  Run it once while Jarvis sits idle and once while you talk to it, before and after an update, and compare.

  powershell -ExecutionPolicy Bypass -File backend\scripts\measure-jarvis.ps1
  powershell -ExecutionPolicy Bypass -File backend\scripts\measure-jarvis.ps1 -Seconds 120 -Interval 2

.PARAMETER Seconds        How long to sample (default 60).
.PARAMETER Interval       Seconds between samples (default 2).
.PARAMETER HudName        Process names of the HUD (default: Jarvis, jarvis-hud).
.PARAMETER BackendMatch   Text that identifies the backend's command line (default: app.main).
.PARAMETER BackendName    Process names the backend runs as (default: python, pythonw).
#>
param(
    [int]$Seconds = 60,
    [int]$Interval = 2,
    [string[]]$HudName = @("Jarvis", "jarvis-hud"),
    [string]$BackendMatch = "app.main",
    [string[]]$BackendName = @("python", "pythonw")
)
$ErrorActionPreference = "Stop"
$cores = [Environment]::ProcessorCount
$onWindows = ($env:OS -eq "Windows_NT")

function Get-CmdLine([int]$procId) {
    try {
        if ($onWindows) { return (Get-CimInstance Win32_Process -Filter "ProcessId = $procId" -ErrorAction Stop).CommandLine }
        return ((Get-Content -Raw "/proc/$procId/cmdline") -replace "`0", " ")
    }
    catch { return "" }
}

function Find-Groups {
    $groups = @{ "HUD (window)" = @(); "Backend (Python)" = @() }
    $groups["HUD (window)"] = @(Get-Process -Name $HudName -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
    $backend = @()
    foreach ($p in (Get-Process -Name $BackendName -ErrorAction SilentlyContinue)) {
        if ((Get-CmdLine $p.Id) -like "*$BackendMatch*") { $backend += $p.Id }
    }
    $groups["Backend (Python)"] = $backend
    return $groups
}

function Read-Proc([int]$procId) {
    try {
        $p = Get-Process -Id $procId -ErrorAction Stop
        $mem = $p.PrivateMemorySize64
        if (-not $mem) { $mem = $p.WorkingSet64 }
        return @{ Cpu = $p.TotalProcessorTime.TotalSeconds; MemMB = $mem / 1MB }
    }
    catch { return $null }
}

$groups = Find-Groups
$names = "HUD (window)", "Backend (Python)"
if (($groups.Values | ForEach-Object { $_.Count } | Measure-Object -Sum).Sum -eq 0) {
    Write-Host "I can't find Jarvis running. Open it first (or pass -HudName / -BackendMatch)." -ForegroundColor Yellow
    exit 1
}
Write-Host ("Sampling for {0}s every {1}s on {2} logical cores..." -f $Seconds, $Interval, $cores)
foreach ($n in $names) { Write-Host ("  {0}: {1} process(es)" -f $n, $groups[$n].Count) }

$prev = @{}
$stats = @{}
foreach ($n in $names) { $stats[$n] = @{ Cpu = @(); Mem = @() } }
$last = Get-Date
foreach ($n in $names) { foreach ($id in $groups[$n]) { $r = Read-Proc $id; if ($r) { $prev[$id] = $r.Cpu } } }

$samples = [Math]::Max(1, [int]($Seconds / $Interval))
for ($i = 0; $i -lt $samples; $i++) {
    Start-Sleep -Seconds $Interval
    $now = Get-Date
    $elapsed = ($now - $last).TotalSeconds
    $last = $now
    foreach ($n in $names) {
        $cpuSec = 0.0; $mem = 0.0
        foreach ($id in $groups[$n]) {
            $r = Read-Proc $id
            if (-not $r) { continue }
            if ($prev.ContainsKey($id)) { $cpuSec += [Math]::Max(0, $r.Cpu - $prev[$id]) }
            $prev[$id] = $r.Cpu
            $mem += $r.MemMB
        }
        $stats[$n].Cpu += ($cpuSec / ($elapsed * $cores)) * 100
        $stats[$n].Mem += $mem
    }
}

function Avg($a) { if ($a.Count) { ($a | Measure-Object -Average).Average } else { 0 } }
function Max($a) { if ($a.Count) { ($a | Measure-Object -Maximum).Maximum } else { 0 } }
$rows = @()
foreach ($n in $names) {
    $rows += [pscustomobject]@{
        Part = $n; Count = $groups[$n].Count
        CpuAvg = [Math]::Round((Avg $stats[$n].Cpu), 2); CpuPeak = [Math]::Round((Max $stats[$n].Cpu), 2)
        RamAvg = [Math]::Round((Avg $stats[$n].Mem), 0); RamPeak = [Math]::Round((Max $stats[$n].Mem), 0)
    }
}
$rows += [pscustomobject]@{
    Part = "TOTAL"; Count = ($rows | Measure-Object Count -Sum).Sum
    CpuAvg = [Math]::Round(($rows | Measure-Object CpuAvg -Sum).Sum, 2); CpuPeak = [Math]::Round(($rows | Measure-Object CpuPeak -Sum).Sum, 2)
    RamAvg = [Math]::Round(($rows | Measure-Object RamAvg -Sum).Sum, 0); RamPeak = [Math]::Round(($rows | Measure-Object RamPeak -Sum).Sum, 0)
}
# Plain aligned text: Format-Table prints nothing in some non-interactive hosts.
$fmt = "{0,-18} {1,5} {2,10} {3,11} {4,11} {5,12}"
Write-Host ""
Write-Host ($fmt -f "Part", "Procs", "CPU avg %", "CPU peak %", "RAM avg MB", "RAM peak MB")
Write-Host ($fmt -f "----", "-----", "---------", "----------", "----------", "-----------")
foreach ($r in $rows) { Write-Host ($fmt -f $r.Part, $r.Count, $r.CpuAvg, $r.CpuPeak, $r.RamAvg, $r.RamPeak) }
Write-Host ""
Write-Host "CPU is a share of the whole machine (100% = every core busy). Idle Jarvis should sit near 0-1%."
Write-Host "Idle with the window shown, then idle with it hidden, then while talking, tells you where the cost is."

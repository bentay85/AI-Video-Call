<#
.SYNOPSIS
  Runs every automated test of the project and prints one PASS/FAIL line each.

.DESCRIPTION
  Groups ("lanes") that load models run one at a time, to leave the computer
  usable; the two light ones (godot, supervisor) run beside them. The steps of
  one lane run one after the other. No two lanes share a port.
    pytest      the backend tests in tests/backend, in three parts; real
                models on the GPU included
    godot       every tests/godot/test_*.gd that needs no real service
    supervisor  test_supervisor.gd, the slowest of those
    backend     test_tts_client.gd against a backend started here (port 8765)
    llm         test_llm_live.py and test_voice_live.py (whole spoken
                conversations) against a real llama-server (port 8080)
  Then, alone because they need the whole graphics card or the desktop:
    test_app_live.gd  the app starts both services and holds a conversation
    test_window.gd    opens the app for a few seconds, checks the rendering

  Tests that need a port that is taken (the app is running) or a missing model
  are skipped, and the last line says so: that was not the full suite.

  Each test's full output goes to logs/test/<name>.out (overwritten every
  run) and the summary to logs/test/run_tests-<stamp>.txt, so a failure can
  be debugged from the files alone. Exit code = number of failures.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tests/run_tests.ps1
  powershell -ExecutionPolicy Bypass -File tests/run_tests.ps1 -NoLive -Only settings
#>
param(
    [switch]$NoLive,             # leave out what needs the real services
    [switch]$NoWindow,           # leave out the test that opens a window
    [switch]$List,               # only show what would run
    [string]$Only = "",          # substring filter on test names
    [string]$Godot = $(if ($env:GODOT) { $env:GODOT } else { "D:\Godot\Godot_v4.7.2-stable_win64_console.exe" })
)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$outDir = Join-Path $root "logs\test"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$summary = Join-Path $outDir "run_tests-$stamp.txt"
$began = Get-Date
$script:results = New-Object System.Collections.ArrayList
$script:skipped = New-Object System.Collections.ArrayList
$script:lastStart = [datetime]::MinValue
$uv = (Get-Command uv -ErrorAction Stop).Source
# Backends started by the live tests (directly or via the Supervisor) log as
# logs/test-tts-*.log, and headless Godot runs as logs/test-godot-*.log, so a
# test run never pushes the app's own tts-/godot- logs out of the keep-20
# window.
$env:TTS_LOG_TAG = "test-tts"

function Write-Summary([string]$line) {
    Write-Host $line
    if (-not $List) { Add-Content -Path $summary -Value $line -Encoding utf8 }
}

function Test-Port([int]$port) {
    $c = New-Object System.Net.Sockets.TcpClient
    try { $c.Connect("127.0.0.1", $port); return $true } catch { return $false } finally { $c.Close() }
}

function Test-Url([string]$url) {
    try { return (Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 $url).StatusCode -eq 200 }
    catch { return $false }
}

function Wait-PortFree([int]$port) {
    $deadline = (Get-Date).AddSeconds(10)
    while ((Test-Port $port) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 300 }
    return -not (Test-Port $port)
}

function Stop-Tree($process) {
    if ($process -and -not $process.HasExited) { & taskkill /F /T /PID $process.Id 2>&1 | Out-Null }
}

# ---- what to run -------------------------------------------------------------

function New-Test([string]$name, [string]$exe, [string[]]$argv, [int]$timeout = 300, [hashtable]$vars = @{}) {
    @{ Kind = "test"; Name = $name; Exe = $exe; Argv = $argv; Timeout = $timeout; Vars = $vars }
}

$liveGodot = @("test_tts_client", "test_app_live")
function New-GodotTest([string]$name, [int]$timeout = 300, [switch]$Visible) {
    $argv = @("--path", ".", "--script", "res://tests/godot/$name.gd")
    if (-not $Visible) { $argv = @("--headless") + $argv }
    # Port 9 answers nobody: only the live tests may talk to a backend, or the
    # others change the settings of the user's running app.
    $vars = @{}
    if ($name -notin $liveGodot) { $vars = @{ TALKAVATAR_BACKEND = "ws://127.0.0.1:9" } }
    New-Test $name $Godot $argv $timeout $vars
}

function New-Pytest([string]$name, [string[]]$argv, [int]$timeout = 900, [hashtable]$vars = @{}) {
    New-Test $name $uv (@("run", "--project", "backend", "pytest") + $argv + @("-q", "-rs")) $timeout $vars
}

# A program the following tests of the lane need; it stops with the lane.
function New-Service([string]$name, [string]$exe, [string[]]$argv, [int]$port, [int]$timeout, [string]$health = "", [hashtable]$vars = @{}) {
    @{ Kind = "service"; Name = $name; Exe = $exe; Argv = $argv; Port = $port; Timeout = $timeout; Health = $health; Vars = $vars }
}

# These lanes load no models, so they may run beside another one.
$lightLanes = @("godot", "supervisor")

# A lane, without the tests that -Only leaves out and services nobody needs.
function New-Lane([string]$name, [object[]]$steps) {
    $keep = @($steps | Where-Object { $_.Kind -eq "service" -or $_.Name.Contains($Only) })
    while ($keep.Count -and $keep[-1].Kind -eq "service") { $keep = @($keep | Select-Object -SkipLast 1) }
    if (-not ($keep | Where-Object { $_.Kind -eq "test" })) { return }
    $queue = New-Object System.Collections.Queue
    $keep | ForEach-Object { $queue.Enqueue($_) }
    [pscustomobject]@{ Name = $name; Heavy = $name -notin $lightLanes; Steps = $queue; Step = $null; Process = $null
        Started = $null; Service = $null; ServiceStep = $null; Broken = "" }
}

# The lane's tests cannot run; say why.
function Skip-Lane($lane, [string]$why) {
    foreach ($step in $lane.Steps) {
        if ($step.Kind -ne "test") { continue }
        [void]$script:skipped.Add($step.Name)
        Write-Summary ("SKIP  {0,-34} {1}" -f $step.Name, $why)
    }
}

# ---- running -----------------------------------------------------------------

# Logs are named by the second: two programs of one kind that start in the same
# second would write one file, so every start waits for its own second.
function Start-Step($step, [string]$out) {
    $wait = 1100 - ((Get-Date) - $script:lastStart).TotalMilliseconds
    if ($wait -gt 0) { Start-Sleep -Milliseconds $wait }
    $script:lastStart = Get-Date
    $argv = $step.Argv | ForEach-Object { if ($_ -match "\s") { "`"$_`"" } else { $_ } }
    $was = @{}
    if ($step.Vars) { foreach ($k in $step.Vars.Keys) {
        $was[$k] = [Environment]::GetEnvironmentVariable($k)
        Set-Item "Env:$k" $step.Vars[$k] } }
    try {
        $p = Start-Process -FilePath $step.Exe -ArgumentList $argv -NoNewWindow -PassThru `
            -RedirectStandardOutput $out -RedirectStandardError "$out.err"
        # Cache the process handle now: without it, Windows PowerShell's
        # Process.ExitCode reads back $null and every test looks like a failure.
        if ($p) { $null = $p.Handle }
        return $p
    } finally {
        foreach ($k in $was.Keys) {
            if ($null -eq $was[$k]) { Remove-Item "Env:$k" } else { Set-Item "Env:$k" $was[$k] } }
    }
}

# A program that a test started can hold the output files for a moment after
# the test has ended, and may still write to them.
function Wait-FileFree([string]$path, [int]$seconds = 10) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ($true) {
        try { [IO.File]::Open($path, "Open", "ReadWrite", "None").Close(); return $true }
        catch { if ((Get-Date) -ge $deadline) { return $false } }
        Start-Sleep -Milliseconds 200
    }
}

function Complete-Test([string]$name, [string]$code, [double]$secs, [string]$out) {
    $free = -not $out -or ((Wait-FileFree $out) -and (Wait-FileFree "$out.err"))
    # an output nobody could check must not count as passed
    if (-not $free -and $code -eq "0") { $code = "OUTPUT IN USE" }
    # one file per test: stdout then stderr
    if ($out -and $free) {
        Add-Content -Path $out -Value "`n--- stderr ---" -Encoding utf8
        Get-Content "$out.err" | Add-Content -Path $out -Encoding utf8
        Remove-Item "$out.err"
    }
    # Godot exits 0 on a script parse error; catch it from the output.
    if ($code -eq "0" -and (Select-String -Path $out -Pattern "SCRIPT ERROR|Parse Error|Failed to load script" -Quiet)) {
        $code = "SCRIPT ERROR"
    }
    $ok = $code -eq "0"
    [void]$script:results.Add([pscustomobject]@{ Name = $name; Ok = $ok })
    Write-Summary ("{0}  {1,-34} {2,6:n1}s  (exit {3})" -f $(if ($ok) { "PASS" } else { "FAIL" }), $name, $secs, $code)
    if (-not $ok -and $out -and (Test-Path $out)) {
        Select-String -Path $out -Pattern "TEST FAIL|^FAILED |^ERROR |SCRIPT ERROR|Parse Error" |
            Select-Object -First 5 | ForEach-Object { Write-Summary "        $($_.Line.Trim())" }
    }
}

# Move a lane on as far as it can go now; false when it is finished.
function Step-Lane($lane) {
    if ($lane.Step) {
        $step = $lane.Step
        $secs = ((Get-Date) - $lane.Started).TotalSeconds
        $out = Join-Path $outDir "$($step.Name).out"
        if ($step.Kind -eq "test") {
            if ($lane.Process.HasExited) {
                $code = "$($lane.Process.ExitCode)"
            } elseif ($secs -gt $step.Timeout) {
                Stop-Tree $lane.Process
                [void]$lane.Process.WaitForExit(5000)
                $code = "TIMEOUT"
            } else { return $true }
            $lane.Process = $null
            Complete-Test $step.Name $code $secs $out
        } else {
            $up = (Test-Port $step.Port) -and (-not $step.Health -or (Test-Url $step.Health))
            if (-not $up) {
                if (-not $lane.Service.HasExited -and $secs -le $step.Timeout) { return $true }
                $lane.Broken = "$($step.Name) did not start, see logs/test/$($step.Name).out.err"
            }
        }
        $lane.Step = $null
    }
    if ($lane.Steps.Count -eq 0) {
        Stop-Tree $lane.Service
        $lane.Service = $null
        return $false
    }
    $step = $lane.Steps.Dequeue()
    if ($step.Kind -eq "service" -and -not (Wait-PortFree $step.Port)) {
        $lane.Broken = "port $($step.Port) is still in use"
    }
    if ($lane.Broken) {
        if ($step.Kind -eq "test") { Complete-Test $step.Name $lane.Broken 0 "" }
        return $true
    }
    $process = Start-Step $step (Join-Path $outDir "$($step.Name).out")
    if (-not $process) {
        $why = "cannot start $($step.Exe)"
        if ($step.Kind -eq "test") { Complete-Test $step.Name $why 0 "" } else { $lane.Broken = $why }
        return $true
    }
    $lane.Step = $step
    $lane.Started = Get-Date
    if ($step.Kind -eq "test") { $lane.Process = $process } else { $lane.Service = $process }
    return $true
}

function Invoke-Lanes([object[]]$lanes) {
    if ($List) {
        foreach ($lane in $lanes) {
            Write-Host "$($lane.Name): $(($lane.Steps | ForEach-Object { $_.Name }) -join ', ')"
        }
        return
    }
    $active = @($lanes)
    try {
        while ($active.Count) {
            # only the first heavy lane moves on; the others wait for it to finish
            $turn = $active | Where-Object { $_.Heavy } | Select-Object -First 1
            $active = @($active | Where-Object { ($_.Heavy -and $_ -ne $turn) -or (Step-Lane $_) })
            Start-Sleep -Milliseconds 100
        }
    } finally {   # also after Ctrl+C: nothing we started may stay behind
        foreach ($lane in $lanes) { Stop-Tree $lane.Process; Stop-Tree $lane.Service }
    }
}

# ---- the suite ---------------------------------------------------------------

# keep the 20 newest summaries, like every other log (R-9)
if (-not $List) {
    Get-ChildItem $outDir -Filter "run_tests-*.txt" | Sort-Object Name -Descending |
        Select-Object -Skip 19 | Remove-Item -ErrorAction SilentlyContinue
}
Write-Summary "run_tests $stamp  godot=$Godot  live=$(-not $NoLive)  window=$(-not $NoWindow)  only=$Only"

$llamaExe = Join-Path $root "bin\llama.cpp\llama-server.exe"
$gguf = Join-Path $root "models\Qwen4-35B-A3B\Qwen4-35B-A3B-UD-IQ1_S-00001-of-00002.gguf"
$mmproj = Join-Path $root "models\Qwen4-35B-A3B\mmproj-BF16.gguf"
$noLlama = -not ((Test-Path $llamaExe) -and (Test-Path $gguf) -and (Test-Path $mmproj))
# asked once, before anything of ours runs: then it is the user's app
$noBackendPort = (-not $NoLive) -and (Test-Port 8765)
$noLlamaPort = (-not $NoLive) -and (Test-Port 8080)
$busy = "port {0} is in use (is the app running?)"
$missing = "llama-server.exe or the Qwen4 model files are missing"

$ownLane = @("test_supervisor", "test_tts_client", "test_app_live", "test_window")
$voice = "tests/backend/test_voice.py"
$slow = "barge or turn or watchdog or cancel"
$lanes = @(
    New-Lane "pytest 1" @(New-Pytest "pytest_voice_turns" @($voice, "-k", $slow))
    New-Lane "pytest 2" @(New-Pytest "pytest_voice_other" @($voice, "-k", "not ($slow)"))
    New-Lane "pytest 3" @(New-Pytest "pytest_backend" @("tests/backend", "--ignore=$voice"))
    New-Lane "godot" @(Get-ChildItem tests\godot\test_*.gd | Sort-Object Name |
        Where-Object { $ownLane -notcontains $_.BaseName } | ForEach-Object { New-GodotTest $_.BaseName })
    New-Lane "supervisor" @(New-GodotTest "test_supervisor")
)
if (-not $NoLive) {
    $lane = New-Lane "backend" @(
        New-Service "backend" $uv @("run", "--project", "backend", "backend") 8765 120
        New-GodotTest "test_tts_client" 180)
    if ($lane -and $noBackendPort) { Skip-Lane $lane ($busy -f 8765) } else { $lanes += $lane }

    # same flags as the app (process_supervisor.gd build_llama_args), compared
    # by tests/backend/test_consistency.py; a key as the app makes one, only for
    # this lane: test_app_live.gd must see the app's own
    $key = @{ LLAMA_API_KEY = [guid]::NewGuid().ToString("N") }
    # the CUDA of the Python packages, as the app gives it to llama-server
    $cuda = @(Get-ChildItem (Join-Path $root "backend\.venv\Lib\site-packages\nvidia\*\bin") -Directory -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    $llamaVars = $key + @{ PATH = (($cuda + $env:PATH) -join ";") }
    $lane = New-Lane "llm" @(
        New-Service "llama-server" $llamaExe @("-m", $gguf, "--mmproj", $mmproj, "-ngl", "99",
            "-ot", "per_layer_token_embd=CPU", "--load-mode", "none", "--lazy-mode", "off",
            "--fit", "off", "-np", "1", "-c", "8192",
            "-b", "1024", "-ub", "1024", "-fa", "auto", "--reasoning", "off",
            "--reasoning-budget", "0", "--host", "127.0.0.1", "--port", "8080", "--no-ui") `
            8080 180 "http://127.0.0.1:8080/health" $llamaVars
        New-Pytest "pytest_llm_live" @("tests/backend/test_llm_live.py", "tests/backend/test_voice_live.py") `
            300 ($key + @{ LLM_LIVE_URL = "http://127.0.0.1:8080" }))
    if ($lane -and $noLlamaPort) { Skip-Lane $lane ($busy -f 8080) }
    elseif ($lane -and $noLlama) { Skip-Lane $lane $missing }
    else { $lanes += $lane }
}
Invoke-Lanes @($lanes | Where-Object { $_ })

if (-not $NoLive) {
    $lane = New-Lane "app" @(New-GodotTest "test_app_live")
    if ($lane -and $noLlama) { Skip-Lane $lane $missing }
    elseif ($lane -and -not $List -and -not ((Wait-PortFree 8765) -and (Wait-PortFree 8080))) {
        Skip-Lane $lane ($busy -f "8765 or 8080")
    } elseif ($lane) { Invoke-Lanes @($lane) }
}
if (-not $NoWindow) {
    $lane = New-Lane "window" @(New-GodotTest "test_window" 60 -Visible)
    if ($lane) { Invoke-Lanes @($lane) }
}
if ($List) { exit 0 }

$failed = @($results | Where-Object { -not $_.Ok } | ForEach-Object { $_.Name })
$left = @()
if ($skipped.Count) { $left += "$($skipped.Count) skipped: $($skipped -join ', ')" }
if ($Only) { $left += "-Only $Only" }
if ($NoLive) { $left += "-NoLive" }
if ($NoWindow) { $left += "-NoWindow" }
Write-Summary ("TOTAL {0} run, {1} failed{2} in {3:n0} s" -f $results.Count, $failed.Count,
    $(if ($failed.Count) { ": " + ($failed -join ", ") } else { "" }), ((Get-Date) - $began).TotalSeconds)
Write-Summary $(if ($left.Count) { "NOT the full suite ($($left -join '; '))" } else { "This was the full suite." })
exit $failed.Count

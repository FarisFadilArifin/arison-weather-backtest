param(
    [Parameter(Mandatory)][string]$DataRoot,
    [string]$OutputDirectory = 'out/audited',
    [string]$StatusPath = 'out/campaign-status.json',
    [ValidateRange(1,8)][int]$Workers = 8,
    [ValidateRange(1,8)][int]$ReplayWorkers = 1,
    [string]$ResumeInventoryDirectory,
    [switch]$ResumeEntryStudy,
    [ValidateRange(1,30)][int]$MaxExitPasses = 10,
    [switch]$PlanOnly
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$data = (Get-Item -LiteralPath $DataRoot).FullName
$output = [IO.Path]::GetFullPath($OutputDirectory, (Get-Location).Path)
$progress = [IO.Path]::GetFullPath($StatusPath, (Get-Location).Path)
[IO.Directory]::CreateDirectory($output) | Out-Null
[IO.Directory]::CreateDirectory((Split-Path -Parent $progress)) | Out-Null
$log = Join-Path $output 'campaign.log'
$entryPlan = Join-Path $output 'entry-plan.json'
$coverage = Join-Path $output 'coverage.json'
$entryReport = Join-Path $output 'entry-study.json'
$report = Join-Path $output 'study.json'
if ($ResumeEntryStudy -and (!$ResumeInventoryDirectory -or $PlanOnly)) {
    throw '-ResumeEntryStudy requires a verified inventory and a full campaign run.'
}
$cache = @('--cache', (Join-Path $data 'telonex'))
$forecastDirectory = Join-Path $data 'forecasts'
$inputs = @(
    '--forecast', (Join-Path $forecastDirectory 'historical-native.json'),
    '--forecast', (Join-Path $forecastDirectory 'sealed-cdf.json'),
    '--forecast', (Join-Path $forecastDirectory 'issued-roster.json'),
    '--forecast', (Join-Path $forecastDirectory 'issued-november.json'),
    '--market-cache', (Join-Path $data 'gamma'),
    '--catalog', (Join-Path $data 'catalog.json'),
    '--oracle', (Join-Path $data 'oracle-full.json')
) + $cache
$batch = @('--workers', "$Workers", '--limit', '50000') + $cache
$replay = @('--replay-workers', "$ReplayWorkers") + $inputs

function Set-Stage($Phase, $Details) {
    $state = [ordered]@{
        updated_wib = [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(7)).ToString('o')
        supervisor_pid = $PID
        phase = $Phase
        details = $Details
    }
    $temporary = $progress + ".$PID.tmp"
    [IO.File]::WriteAllText($temporary, ($state | ConvertTo-Json -Depth 6))
    [IO.File]::Move($temporary, $progress, $true)
}

function Invoke-Backtest([string]$Label, [string[]]$Arguments) {
    Set-Stage $Label 'Running'
    Add-Content -LiteralPath $log -Value "[$(Get-Date -Format o)] $Label"
    $last = $null
    & uv run --locked arison-backtest @Arguments 2>&1 | ForEach-Object {
        $line = $_.ToString()
        Add-Content -LiteralPath $log -Value $line
        if ($line.StartsWith('{')) {
            $last = $line | ConvertFrom-Json
            Set-Stage $Label $last
        }
    }
    if ($LASTEXITCODE -ne 0) {
        throw "$Label exited with code $LASTEXITCODE. See $log"
    }
    if ($null -eq $last) { throw "$Label returned no machine-readable result. See $log" }
    return $last
}

function Check-Acquisition($label, $option, $path) {
    Invoke-Backtest $label (@('check-acquisition', $option, $path) + $cache)
}

try {
    $lock = [IO.File]::Open(
        (Join-Path $data 'campaign.lock'), [IO.FileMode]::OpenOrCreate,
        [IO.FileAccess]::ReadWrite, [IO.FileShare]::None
    )
} catch [IO.IOException] {
    throw "Could not lock this campaign's data directory. An existing supervisor may hold the lock."
}
try {
    if ($ResumeInventoryDirectory -and !$PlanOnly) {
        $prior = (Get-Item -LiteralPath $ResumeInventoryDirectory).FullName
        $coverage = Join-Path $prior 'coverage.json'
        $inventory = Get-Content -LiteralPath $coverage -Raw | ConvertFrom-Json
        $previousLog = Get-Content -LiteralPath (Join-Path $prior 'campaign.log') -Raw
        $verified = [regex]::Matches($previousLog, '(?m)^.*\] Verify entry acquisition\r?\n(\{[^\r\n]+\})')
        if (!$verified.Count) { throw 'The saved inventory has no entry verification receipt.' }
        $entries = $verified[-1].Groups[1].Value | ConvertFrom-Json
        if ($entries.planned -ne $inventory.entry_partitions_planned -or
            [int]$entries.unverified -ne 0 -or
            [int]$entries.verified + [int]$entries.missing -ne [int]$entries.planned) {
            throw 'The saved entry acquisition verification is incomplete.'
        }
        Set-Stage 'Reuse verified entry acquisition' $entries
        Add-Content -LiteralPath $log -Value "[$(Get-Date -Format o)] Reuse verified entry acquisition from $prior"
    } else {
        $plan = Invoke-Backtest 'Build entry acquisition plan' (@('plan','--output',$entryPlan) + $inputs)
        if ($PlanOnly) {
            Set-Stage 'Entry acquisition plan ready' @{ entry_plan = $entryPlan; planned = $plan.planned }
            return
        }
        for ($attempt = 1; $attempt -le 3; $attempt++) {
            $null = Invoke-Backtest "Entry acquisition attempt $attempt" (
                @('acquire','--from-plan',$entryPlan) + $batch
            )
            $entries = Check-Acquisition 'Verify entry acquisition' '--from-plan' $entryPlan
            if ([int]$entries.unverified -eq 0) { break }
        }
        $null = Invoke-Backtest 'Full coverage inventory' (@('inventory','--output',$coverage) + $inputs)
    }
    if ($ResumeEntryStudy) {
        $saved = Get-Content -LiteralPath $entryReport -Raw | ConvertFrom-Json -AsHashtable
        if ($saved.start -ne $inventory.start -or $saved.end -ne $inventory.end -or
            $saved.station_days -ne $inventory.station_days -or
            $saved.common_station_days -ne $inventory.common_station_days -or
            $saved.entry_partitions_planned -ne $inventory.entry_partitions_planned -or
            ($saved.entry_delays_minutes -join ',') -ne '0,15,30,45,60' -or
            $saved.variants.Count -ne 130 -or
            @($saved.variants.Keys | Where-Object { $_ -notlike '*/settle/portfolio' }).Count) {
            throw 'The saved entry study does not match the campaign scope.'
        }
        $sourceFiles = @(
            (Join-Path $forecastDirectory 'historical-native.json'),
            (Join-Path $forecastDirectory 'sealed-cdf.json'),
            (Join-Path $forecastDirectory 'issued-roster.json'),
            (Join-Path $forecastDirectory 'issued-november.json'),
            (Join-Path $data 'catalog.json'),
            (Join-Path $data 'oracle-full.json'),
            'config/awc-templates.json'
        )
        $savedHashes = @{}
        foreach ($entry in $saved.input_evidence.file_sha256.GetEnumerator()) {
            $savedHashes[[IO.Path]::GetFullPath($entry.Key, (Get-Location).Path)] = $entry.Value
        }
        foreach ($sourceFile in $sourceFiles) {
            $sourcePath = [IO.Path]::GetFullPath($sourceFile, (Get-Location).Path)
            if ((Get-FileHash -LiteralPath $sourcePath -Algorithm SHA256).Hash -ne
                $savedHashes[$sourcePath]) {
                throw "The saved entry study input has changed: $sourceFile"
            }
        }
        Set-Stage 'Reuse completed entry study' @{ result = $entryReport; regimes = $saved.variants.Count }
        Add-Content -LiteralPath $log -Value "[$(Get-Date -Format o)] Reuse completed entry study from $entryReport"
    } else {
        $null = Invoke-Backtest 'Entry study' (@('study','--entry-only','--output',$entryReport) + $replay)
    }
    $current = $entryReport
    for ($pass = 1; $pass -le $MaxExitPasses; $pass++) {
        $exits = Check-Acquisition "Verify exit coverage before pass $pass" '--from-study' $current
        if ($current -eq $report -and [int]$exits.unverified -eq 0) { break }
        if ([int]$exits.unverified -gt 0) {
            $null = Invoke-Backtest "Exit acquisition pass $pass" (
                @('acquire-exits','--from-study',$current) + $batch
            )
        }
        $null = Invoke-Backtest "Portfolio study pass $pass" (@('study','--output',$report) + $replay)
        $current = $report
    }
    $exits = Check-Acquisition 'Verify final exit requests' '--from-study' $report
    $details = @{
        coverage = $coverage
        result = $report
        entry_acquisition = $entries
        exit_acquisition = $exits
        exit_passes = [Math]::Min($pass, $MaxExitPasses)
    }
    if ([int]$entries.unverified -gt 0 -or [int]$exits.unverified -gt 0) {
        Set-Stage 'Replay produced partial results with acquisitions pending' $details
        exit 2
    }
    Set-Stage 'Replay finished for verified available evidence' $details
} catch {
    Set-Stage 'Campaign stopped' $_.Exception.Message
    Add-Content -LiteralPath $log -Value $_.Exception.Message
    exit 1
} finally {
    $lock.Dispose()
}

param(
    [string]$Replay = "",
    [string]$PickedReplay = "",
    [string]$ScaledReplay = "",
    [string]$Output = "",
    [string]$Plotly = "",
    [string]$Chrome = "C:/Program Files/Google/Chrome/Application/chrome.exe",
    [switch]$Follow
)

$ErrorActionPreference = "Stop"
$Project = Split-Path -Parent $PSScriptRoot
if (!$Replay) { $Replay = Join-Path $Project "out/15m-replay" }
if (!$Output) { $Output = Join-Path $Project "out/collaborator" }
$Python = Join-Path $Project ".venv/Scripts/python.exe"
$Manifest = Join-Path $Replay "manifest.json"
$Manifests = @($Manifest)
$ExtraArgs = @()
if ($Plotly) { $ExtraArgs += @("--plotly", $Plotly) }
if ($PickedReplay) {
    $Manifests += Join-Path $PickedReplay "manifest.json"
    $ExtraArgs += @("--picked-replay", $PickedReplay)
}
if ($ScaledReplay) {
    $Manifests += Join-Path $ScaledReplay "manifest.json"
    $ExtraArgs += @("--scaled-replay", $ScaledReplay)
}
$Scratch = Join-Path ([IO.Path]::GetTempPath()) ("arison-15m-print-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $Scratch | Out-Null
$PrintSource = Join-Path $Scratch "findings.html"
$ScratchPdf = Join-Path $Scratch "findings.pdf"
$ReportPdf = Join-Path $Output "arison-weather-backtest-findings.pdf"
$LastWrite = ""

function ManifestStamp {
    return (($Manifests | ForEach-Object {
        if (Test-Path -LiteralPath $_) { (Get-Item -LiteralPath $_).LastWriteTimeUtc.Ticks } else { 0 }
    }) -join ":")
}

try {
    do {
        if (Test-Path -LiteralPath $Manifest) {
            $WriteTime = ManifestStamp
            if ($WriteTime -ne $LastWrite) {
                & $Python (Join-Path $PSScriptRoot "build-15m-summary.py") --replay $Replay --output $Output --print-source $PrintSource @ExtraArgs
                if ($LASTEXITCODE -ne 0) { throw "Report generation failed" }
                $Uri = ([Uri]$PrintSource).AbsoluteUri
                $Profile = Join-Path $Scratch "chrome"
                $Arguments = @("--headless", "--disable-gpu", "--no-pdf-header-footer",
                    ('"--user-data-dir={0}"' -f $Profile), ('"--print-to-pdf={0}"' -f $ScratchPdf), $Uri)
                $Process = Start-Process -FilePath $Chrome -ArgumentList $Arguments -WindowStyle Hidden -Wait -PassThru
                if ($Process.ExitCode -ne 0 -or !(Test-Path -LiteralPath $ScratchPdf)) {
                    throw "Chrome failed to print the findings"
                }
                Copy-Item -LiteralPath $ScratchPdf -Destination $ReportPdf
                $LastWrite = $WriteTime
            }
            $Pending = $Manifests | Where-Object {
                !(Test-Path -LiteralPath $_) -or
                (Get-Content -LiteralPath $_ -Raw | ConvertFrom-Json).status -notin @("complete", "failed")
            }
            if (!$Pending -and (ManifestStamp) -eq $LastWrite) { break }
        } elseif (!$Follow) {
            throw "Replay manifest is unavailable at $Manifest"
        }
        if ($Follow) { Start-Sleep -Seconds 45 }
    } while ($Follow)
} finally {
    foreach ($File in @($PrintSource, $ScratchPdf)) {
        if (Test-Path -LiteralPath $File) { Remove-Item -LiteralPath $File }
    }
}

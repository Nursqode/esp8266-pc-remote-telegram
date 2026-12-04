param(
    [string]$Mode = "abs",
    [int]$Seconds = 0
)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$s = $mgr.GetCurrentSession()
if (-not $s) {
    Write-Output "ERR|NONE"
    exit
}
$tl = $s.GetTimelineProperties()
$curSec = [int][Math]::Floor($tl.Position.TotalSeconds)
$endSec = [int][Math]::Floor($tl.EndTime.TotalSeconds)
if ($Mode -eq "rel") {
    $targetSec = $curSec + $Seconds
} else {
    $targetSec = $Seconds
}
if ($targetSec -lt 0) { $targetSec = 0 }
if ($endSec -gt 0 -and $targetSec -gt $endSec) { $targetSec = $endSec }
[long]$ticks = [long]$targetSec * 10000000L
$ok = Await ($s.TryChangePlaybackPositionAsync($ticks)) ([bool])
if ($ok) {
    Write-Output ("OK|" + $targetSec + "|" + $endSec)
} else {
    Write-Output "ERR|DENIED"
}

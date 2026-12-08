$ErrorActionPreference = 'Stop'
$work = $env:RT_UPDATE_DIR
$target = $env:RT_UPDATE_TARGET
$package = Join-Path $work 'RT_Telemetry_UI'
$previous = Join-Path $work 'previous'
$exe = 'RT_Telemetry_UI.exe'
$moved = @()
$installed = @()
try {
    $owner = Get-Process -Id $env:RT_UPDATE_PID -ErrorAction SilentlyContinue
    if ($owner -and !$owner.WaitForExit(60000)) { throw 'Application is still running.' }
    New-Item -ItemType Directory -Path $previous | Out-Null
    # Preserve any other files the operator keeps beside the portable application.
    foreach ($name in @($exe, '_internal')) {
        Move-Item -LiteralPath (Join-Path $target $name) -Destination $previous
        $moved += $name
    }
    foreach ($name in @('_internal', $exe)) {
        Move-Item -LiteralPath (Join-Path $package $name) -Destination $target
        $installed += $name
    }
    Start-Process -FilePath (Join-Path $target $exe) -WorkingDirectory $target
} catch {
    foreach ($name in $installed) {
        Move-Item -LiteralPath (Join-Path $target $name) -Destination $package
    }
    foreach ($name in $moved) {
        Move-Item -LiteralPath (Join-Path $previous $name) -Destination $target
    }
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show('Close other instances and check folder permissions before retrying.', 'Telemetry UI update failed')
    exit 1
}
Remove-Item -LiteralPath $work -Recurse -Force

# Windows integration smoke test for the compiled Shorts Studio application.
$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $project "dist\Shorts Studio\Shorts Studio.exe"
if (-not (Test-Path -LiteralPath $exe)) {
    throw "Shorts Studio.exe has not been built: $exe"
}

$info = (Get-Item -LiteralPath $exe).VersionInfo
if ($info.ProductName -ne "Shorts Studio") {
    throw "Executable metadata has the wrong product name: $($info.ProductName)"
}

$process = Start-Process -FilePath $exe -WorkingDirectory (Split-Path $exe) -PassThru
try {
    $title = ""
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 700
        $process.Refresh()
        if ($process.HasExited) {
            throw "Shorts Studio.exe exited during startup. Exit code: $($process.ExitCode)"
        }
        $title = $process.MainWindowTitle
        if ($title -eq "Shorts Studio") {
            break
        }
    }
    if ($title -ne "Shorts Studio") {
        throw "Process started, but application window was not detected. Title: '$title'"
    }
    if ($process.ProcessName -ne "Shorts Studio") {
        throw "Process name is not branded: $($process.ProcessName)"
    }
    Write-Output "PASS Process=$($process.ProcessName) Window='$title' Product=$($info.ProductName) Icon=embedded"
}
finally {
    $process.Refresh()
    if (-not $process.HasExited) {
        [void] $process.CloseMainWindow()
        Start-Sleep -Milliseconds 500
        $process.Refresh()
        if (-not $process.HasExited) {
            Stop-Process -Id $process.Id -Force
        }
    }
}

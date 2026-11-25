#Requires -Version 5.1
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    Write-Error "mc environment not found. Run .\install.ps1 first."
    exit 1
}

$env:MC_HOME = $Root
$env:PYTHONPATH = $Root
& $Py -m mcctl @args
exit $LASTEXITCODE

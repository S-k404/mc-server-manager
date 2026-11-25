#Requires -Version 5.1
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $UvBin = Join-Path $env:USERPROFILE ".local\bin"
    if (Test-Path $UvBin) {
        $env:Path = "$UvBin;$env:Path"
    }
}

& uv sync

$BinDir = if ($env:MC_BIN_DIR) { $env:MC_BIN_DIR } else { Join-Path $env:LOCALAPPDATA "mcctl\bin" }
New-Item -ItemType Directory -Path $BinDir -Force | Out-Null

$CmdTarget = Join-Path $BinDir "mc.cmd"
$PsTarget = Join-Path $BinDir "mc.ps1"

$CmdBody = "@echo off`r`ncall `"$Root\mc.cmd`" %*`r`n"
Set-Content -Path $CmdTarget -Value $CmdBody -Encoding Ascii

$PsBody = "& `"$Root\mc.ps1`" @args`r`n"
Set-Content -Path $PsTarget -Value $PsBody -Encoding Utf8

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
$Segments = @()
if ($UserPath) {
    $Segments = $UserPath -split ";" | Where-Object { $_ }
}
if ($Segments -notcontains $BinDir) {
    $NewPath = ($Segments + $BinDir) -join ";"
    [Environment]::SetEnvironmentVariable("Path", $NewPath, "User")
    $env:Path = "$BinDir;$env:Path"
    Write-Host "Added $BinDir to user PATH (open a new terminal if existing shells do not see 'mc')."
}

Write-Host "mc installed in $BinDir. Run: mc"

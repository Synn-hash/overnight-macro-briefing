$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = "C:\Users\Yining\.local\bin\python3.12.exe"
$LogDir = Join-Path $ProjectDir "output"
$LogFile = Join-Path $LogDir "scheduler.log"

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
Set-Location $ProjectDir

$ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
Add-Content -Path $LogFile -Value "================ [$ts] Scheduled run started ================" -Encoding UTF8

& $PythonExe "run_briefing.py" 2>&1 | ForEach-Object {
    Add-Content -Path $LogFile -Value "$_" -Encoding UTF8
}

$code = $LASTEXITCODE
$tsEnd = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
Add-Content -Path $LogFile -Value "================ [$tsEnd] Finished with exit code $code ================" -Encoding UTF8
exit $code

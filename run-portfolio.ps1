param([int]$Port = 8007, [switch]$Reset)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
# -Reset discards demo edits and restores the seeded synthetic clinic on start.
if ($Reset) {
  $demoData = Join-Path $PSScriptRoot '.custody-demo'
  if ((Split-Path -Leaf $demoData) -eq '.custody-demo' -and (Test-Path -LiteralPath $demoData)) {
    Remove-Item -LiteralPath $demoData -Recurse -Force
    Write-Host 'Demo data reset.'
  }
}
$env:CUSTODY_PORTFOLIO_DEMO = '1'
$env:CUSTODY_DATA_DIR = Join-Path $PSScriptRoot '.custody-demo'
$env:CUSTODY_PUBLIC_ORIGIN = "http://127.0.0.1:$Port"
$env:CUSTODY_SMTP_HOST = '127.0.0.1'
$env:CUSTODY_SMTP_PORT = '1025'
$env:CUSTODY_SMTP_FROM = 'portfolio@example.test'
$env:CUSTODY_SMTP_USER = ''
$env:CUSTODY_SMTP_PASSWORD = ''
$env:CUSTODY_MEDIA_KEY = ''
$env:CUSTODY_FHIR_BASE = ''
$env:CUSTODY_FHIR_TOKEN = ''
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) { $python = 'python' }
& $python -m uvicorn custody.api:app --host 127.0.0.1 --port $Port
exit $LASTEXITCODE

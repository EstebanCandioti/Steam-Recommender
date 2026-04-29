$ErrorActionPreference = "Stop"

function Resolve-Iscc {
  $candidates = @(
    (Get-Command ISCC.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
    "$env:ProgramFiles(x86)\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
  ) | Where-Object { $_ -and (Test-Path $_) }

  return $candidates | Select-Object -First 1
}

$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $projectRoot
New-Item -ItemType Directory -Force -Path (Join-Path $projectRoot "release") | Out-Null

Write-Host "== Steam Recommender: build del ejecutable =="
& python tools/build_windows.py
if ($LASTEXITCODE -ne 0) {
  exit $LASTEXITCODE
}

$iscc = Resolve-Iscc
if (-not $iscc) {
  Write-Error "No se encontró Inno Setup Compiler (ISCC.exe). Instálalo o agrégalo al PATH."
}

$issFile = Join-Path $projectRoot "installer\windows\SteamRecommender.iss"
Write-Host "Usando ISCC en: $iscc"
Write-Host ""
Write-Host "== Steam Recommender: build del instalador =="
& $iscc $issFile
if ($LASTEXITCODE -ne 0) {
  exit $LASTEXITCODE
}

Write-Host ""
Write-Host "Instalador generado en release\\SteamRecommender-Setup.exe"
Write-Host "El desinstalador se crea automáticamente al instalar con Inno Setup."

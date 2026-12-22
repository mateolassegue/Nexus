<#
.SYNOPSIS
  Nexus — Installateur & Déployeur 1-ligne universel (Windows PowerShell)

  Usage distant (1 ligne) :
    irm https://raw.githubusercontent.com/mateolassegue/Nexus/main/install-nexus.ps1 | iex

  Usage local :
    .\install-nexus.ps1
#>

$ErrorActionPreference = "Stop"

$RepoUrl = if ($env:NEXUS_REPO_URL) { $env:NEXUS_REPO_URL } else { "https://github.com/mateolassegue/Nexus.git" }
$InstallDir = if ($env:NEXUS_DIR) { $env:NEXUS_DIR } else { Join-Path $env:USERPROFILE "nexus" }

$PythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
    $PythonCmd = Get-Command python3 -ErrorAction SilentlyContinue
}
if (-not $PythonCmd) {
    throw "Python 3.10+ requis. Installez-le depuis https://python.org"
}

if ((Test-Path ".\nexus.py") -and (Test-Path ".\backend")) {
    $TargetDir = (Get-Location).Path
} else {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw "Git requis pour le clonage automatique (https://git-scm.com)."
    }
    if (Test-Path (Join-Path $InstallDir ".git")) {
        Write-Host "[Nexus] Mise à jour dans $InstallDir..." -ForegroundColor Cyan
        git -C $InstallDir pull --ff-only
    } else {
        Write-Host "[Nexus] Clonage de Nexus dans $InstallDir..." -ForegroundColor Cyan
        git clone $RepoUrl $InstallDir
    }
    $TargetDir = $InstallDir
}

Set-Location $TargetDir
& $PythonCmd.Source "nexus.py" "--open" @args

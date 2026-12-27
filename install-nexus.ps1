<#
.SYNOPSIS
  Nexus — Installateur & Déployeur 1-ligne universel (Windows PowerShell)
  Installe automatiquement les prérequis manquants (Git, Python 3, Node.js LTS,
  Ollama), compile l'interface et démarre Nexus.

  Usage distant (1 ligne) :
    irm https://raw.githubusercontent.com/mateolassegue/Nexus/main/install-nexus.ps1 | iex

  Usage local :
    .\install-nexus.ps1
    .\install-nexus.ps1 --install-only
#>

$ErrorActionPreference = "Stop"

$RepoUrl = if ($env:NEXUS_REPO_URL) { $env:NEXUS_REPO_URL } else { "https://github.com/mateolassegue/Nexus.git" }
$InstallDir = if ($env:NEXUS_DIR) { $env:NEXUS_DIR } else { Join-Path $env:USERPROFILE "nexus" }

$SkipOllama = $args -contains "--no-ollama"
$SkipSysDeps = $args -contains "--no-install-deps"

function Refresh-SessionPath {
    $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $extraPaths = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Ollama"),
        (Join-Path $env:ProgramFiles "nodejs"),
        (Join-Path $env:ProgramFiles "Git\cmd")
    ) | Where-Object { $_ -and (Test-Path $_) }
    $combined = @($machinePath, $userPath) + $extraPaths | Where-Object { $_ }
    $env:Path = ($combined -join ";")
}

function Install-WithWinget {
    param([string]$PackageId, [string]$Label)
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        return $false
    }
    Write-Host "[Nexus] Installation automatique de $Label ($PackageId)..." -ForegroundColor Cyan
    winget install -e --id $PackageId --accept-package-agreements --accept-source-agreements
    Refresh-SessionPath
    return $true
}

function Find-PythonCmd {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) { $cmd = Get-Command python3 -ErrorAction SilentlyContinue }
    return $cmd
}

if (-not $SkipSysDeps) {
    if (-not (Find-PythonCmd)) {
        Install-WithWinget -PackageId "Python.Python.3.12" -Label "Python 3.12" | Out-Null
    }
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Install-WithWinget -PackageId "Git.Git" -Label "Git" | Out-Null
    }
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        Install-WithWinget -PackageId "OpenJS.NodeJS.LTS" -Label "Node.js LTS" | Out-Null
    }
    if (-not $SkipOllama -and -not (Get-Command ollama -ErrorAction SilentlyContinue)) {
        Install-WithWinget -PackageId "Ollama.Ollama" -Label "Ollama" | Out-Null
    }
}

$PythonCmd = Find-PythonCmd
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
if ($args -contains "--install-only" -or $args -contains "--check") {
    & $PythonCmd.Source "nexus.py" @args
} else {
    & $PythonCmd.Source "nexus.py" "--open" @args
}

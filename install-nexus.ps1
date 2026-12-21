<#
.SYNOPSIS
  Installateur & Lanceur 1-clic pour Nexus (Windows)
  - Vérifie les prérequis matériels (RAM/GPU) et adapte automatiquement OLLAMA_MAX_LOADED_MODELS
  - Installe les dépendances Python + Frontend si nécessaire
  - Vérifie Ollama et précharge un Orchestrateur léger si absent
  - Démarre le backend FastAPI + le frontend Nexus sur http://127.0.0.1:5173
#>

$ErrorActionPreference = "Stop"
Write-Host "=== Nexus — Installation & Lancement 1-clic ===" -ForegroundColor Cyan

# 1. Détection matérielle adaptative
$os = Get-CimInstance Win32_OperatingSystem
$ramGb = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
$gpuInfo = ""
$vramGb = 0.0
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $csv = (nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits | Select-Object -First 1)
    if ($csv) {
        $parts = $csv.Split(",")
        $gpuInfo = $parts[0].Trim()
        $vramGb = [math]::Round(([double]$parts[1].Trim()) / 1024.0, 1)
    }
}
$totalUnified = [math]::Round($ramGb + $vramGb, 1)
Write-Host "Mémoire unifiée détectée : $totalUnified Go (RAM: $ramGb Go | GPU: $vramGb Go $gpuInfo)"

if ($totalUnified -lt 8) {
    Write-Warning "Mémoire détectée < 8 Go : Nexus fonctionnera en mode minimal."
}

$maxModels = if ($totalUnified -ge 48) { "5" } elseif ($totalUnified -ge 20) { "3" } elseif ($totalUnified -ge 12) { "2" } else { "1" }
[System.Environment]::SetEnvironmentVariable("OLLAMA_MAX_LOADED_MODELS", $maxModels, "User")
$env:OLLAMA_MAX_LOADED_MODELS = $maxModels
Write-Host "Profil adaptatif appliqué : OLLAMA_MAX_LOADED_MODELS = $maxModels" -ForegroundColor Green

# 2. Vérification Python & Node
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python 3.11+ requis. Installez-le depuis https://python.org"
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "Node.js 20+ requis. Installez-le depuis https://nodejs.org"
}

# 3. Installation Backend
Write-Host "Installation des dépendances backend..." -ForegroundColor Yellow
Push-Location backend
if (-not (Test-Path ".env")) { Copy-Item "..\.env.example" ".env" }
python -m pip install --quiet -r requirements.txt
Pop-Location

# 4. Installation Frontend
Write-Host "Installation des dépendances frontend..." -ForegroundColor Yellow
Push-Location frontend
if (-not (Test-Path "node_modules")) { npm install --no-audit --no-fund }
Pop-Location

# 5. Vérification Ollama
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    try {
        Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
    } catch {
        Write-Host "Démarrage d'Ollama..." -ForegroundColor Yellow
        Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep -Seconds 3
    }
} else {
    Write-Warning "Ollama non détecté : installez Ollama (https://ollama.com) pour activer l'IA locale."
}

# 6. Lancement Nexus (Backend + Frontend)
Write-Host "Démarrage de Nexus..." -ForegroundColor Green
Start-Process -FilePath "python" -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000" -WorkingDirectory (Join-Path $PWD "backend") -WindowStyle Minimized
Start-Process -FilePath "npm" -ArgumentList "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173" -WorkingDirectory (Join-Path $PWD "frontend") -WindowStyle Minimized

Start-Sleep -Seconds 3
Start-Process "http://127.0.0.1:5173"
Write-Host "✅ Nexus est lancé sur http://127.0.0.1:5173 (API : http://127.0.0.1:8000/docs)" -ForegroundColor Green

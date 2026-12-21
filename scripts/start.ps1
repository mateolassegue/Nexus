# Script de lancement PowerShell — Tekhnica AI Cockpit
param(
    [switch]$WithN8n,
    [switch]$HostLlm
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path ".env")) {
    Write-Host "Création de .env à partir de .env.example..." -ForegroundColor Yellow
    Copy-Item ".env.example" ".env"
    Write-Host "Pensez à personnaliser SECRET_KEY, ENCRYPTION_KEY et LITELLM_MASTER_KEY dans .env." -ForegroundColor Yellow
}

New-Item -ItemType Directory -Force -Path "data\nas-demo\alpha-electronique\datasheets" | Out-Null
New-Item -ItemType Directory -Force -Path "data\nas-demo\beta-bureau-etudes\erp" | Out-Null

$composeArgs = @("-f", "docker-compose.yml")
if ($HostLlm) {
    $composeArgs += @("-f", "docker-compose.host-llm.yml")
}
if ($WithN8n) {
    $composeArgs += @("--profile", "automation")
}
$composeArgs += @("up", "-d", "--build")

Write-Host "Démarrage de Tekhnica AI Cockpit..." -ForegroundColor Cyan
& docker compose @composeArgs

Write-Host ""
Write-Host "Tekhnica AI Cockpit est démarré (local, zéro sortie Internet)." -ForegroundColor Green
Write-Host "  Interface HTTPS          : https://localhost:8443"
Write-Host "  Documentation API        : https://localhost:8443/docs"
Write-Host "  Passerelle LiteLLM (IDE) : https://localhost:8443/litellm/v1"
if ($WithN8n) {
    Write-Host "  Automatisation n8n       : https://localhost:8443/n8n/"
}

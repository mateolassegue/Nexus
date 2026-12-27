# Nexus — Tekhnica AI Cockpit

Plateforme web unifiée, sobre et sécurisée (multi-tenant) pour **piloter, visualiser, diagnostiquer et éditer** des chaînes d'agents IA locales (`Ollama`, `llama.cpp`, `MLX`, `vLLM`, `LiteLLM` ou toute API compatible OpenAI `/v1`), connectées au **RAG local / Qdrant** et au **stockage privé (Vault / NAS)**.

---

## Déploiement 1-ligne (Linux, macOS, Windows)

Une seule commande installe automatiquement **tous les prérequis** (`Git`, `Python 3`, `Node.js/npm`, `zstd`/`pciutils` et **Ollama**), clone le dépôt, crée l'environnement Python isolé, compile l'interface, détecte le matériel, démarre Ollama avec un profil mémoire adapté, détecte l'IP de l'appareil et lance le serveur web sur le **premier port libre** (port `80` en priorité → `http://<IP>`, puis bascule automatique `8000 → 8080 → 8088 → 8888 → 3000 → 5000 → 9000`).

### Linux / macOS
```sh
curl -fsSL https://raw.githubusercontent.com/mateolassegue/Nexus/main/install-nexus.sh | sh
```

### Windows (PowerShell)
```powershell
irm https://raw.githubusercontent.com/mateolassegue/Nexus/main/install-nexus.ps1 | iex
```

### Déjà cloné en local (tous systèmes)
```bash
python3 nexus.py
# Options utiles :
# python3 nexus.py --check                             # Diagnostic matériel + IP/port sans lancer
# python3 nexus.py --install-only                      # Installer tout (venv, frontend, Ollama) sans lancer le serveur
# python3 nexus.py --port 8080                         # Forcer un port prioritaire
# python3 nexus.py --memory-mode manual --memory-limit 16 --storage-mode manual --storage-limit 50
```

---

## Les 2 environnements de ressources dynamiques

Nexus gère en temps réel **2 environnements distincts**, configurables en mode **Auto (max dynamique)** ou **Manuel (plafond Go)** dans **Paramètres → Place & Stockage** (`/api/cluster/resources`) :

1. **Mémoire vive (RAM) & VRAM GPU *(Modèles IA)***
   - Scanne dynamiquement la RAM et la VRAM réellement libres selon les autres programmes actifs sur la machine.
   - Calcule le budget effectif en temps réel (avec réserve OS), le nombre recommandé de modèles chauds simultanés et la compatibilité en direct de chaque modèle (`GPU OK` / `RAM OK` / `Trop grand`).
2. **Stockage disque *(Mémoire des IA, Presets d'agents & Modèles)***
   - Mesure séparément les poids des modèles IA, la mémoire IA (RAG, Coffre-fort/Vaults, archives NAS) et la bibliothèque de presets d'agents & chaînes d'agents.
   - Applique le quota dynamique (`auto`) ou manuel (`manual`) choisi par l'utilisateur.

---

## Comptes de démonstration (seed automatique)

| Rôle | Email | Mot de passe |
|---|---|---|
| **Entreprise Alpha** *(Électronique & Embarqué)* | `operateur@alpha-elec.local` | `AlphaDemo2026!` |
| **Admin Plateforme** | `admin@tekhnica.local` | `AdminTekhnica2026!` |
| **Entreprise Beta** *(Bureau d'études & ERP)* | `ingenieur@beta-erp.local` | `BetaDemo2026!` |

---

## Architecture du dépôt

```text
Nexus/
├── nexus.py                # Lanceur autonome universel (IP auto, port libre, 2 env., venv + build)
├── install-nexus.sh        # Installateur 1-ligne Linux / macOS
├── install-nexus.ps1       # Installateur 1-ligne Windows PowerShell
├── backend/                # API FastAPI + WebSocket + RAG local + gestionnaire dynamique des ressources
├── frontend/               # Interface React + TypeScript + Vite + Tailwind + React Flow
├── data/nas-demo/          # Jeu de documents de démonstration (Alpha / Beta)
├── infra/                  # Configurations Docker production (Caddy, LiteLLM, Qdrant)
├── scripts/                # Scripts Docker (start.sh / start.ps1), Mac (start-mac.sh), Colab
└── docker-compose.yml      # Déploiement Docker Compose durci (100 % hors-ligne, rootless)
```

---

## Déploiement Docker Compose durci (production hors-ligne)

```bash
cp .env.example .env
./scripts/start.sh                    # Linux / macOS
# ou .\scripts\start.ps1              # Windows PowerShell
```

## Tests automatisés

```bash
cd backend
python3 -m pytest -v
```

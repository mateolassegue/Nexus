# Tekhnica AI Cockpit

Plateforme web unifiée, sobre et sécurisée (multi-tenant) permettant à plusieurs entreprises industrielles de **pilotage, visualisation, diagnostic et édition** de leurs chaînes d’agents IA locales (`llama.cpp`, `Ollama`, `MLX`, `vLLM`, `LiteLLM` ou toute API compatible OpenAI `/v1`), reliées à **Qdrant (BGE-M3)** et à leur **stockage NAS privé**.

> Conçue pour un déploiement **100 % local / hors-ligne (zéro sortie Internet)** via Docker Compose durci (compatible `rootless`).

---

## Comptes de démonstration (seed automatique)

Au premier démarrage, la base est automatiquement peuplée avec des données fictives réalistes :

| Rôle | Email | Mot de passe | Contenu |
|---|---|---|---|
| **Admin Plateforme** | `admin@tekhnica.local` | `AdminTekhnica2026!` | Vue multi-entreprises, création de tenants, catalogue global |
| **Entreprise Alpha** *(Électronique & Embarqué)* | `operateur@alpha-elec.local` | `AlphaDemo2026!` | 2 chaînes actives (**dont 1 avec un nœud simulé en panne** pour tester le diagnostic visuel & la bascule de secours), NAS simulé |
| **Entreprise Beta** *(Bureau d’études & ERP)* | `ingenieur@beta-erp.local` | `BetaDemo2026!` | 1 chaîne opérationnelle (RAG + Odoo/Mails), connecteurs LiteLLM & MLX |

Le catalogue global contient les **5 presets** prêts à être déployés dans l’espace isolé de chaque entreprise.

---

## Architecture cible (Docker Compose durci)

- **Caddy** (`infra/caddy/Caddyfile`) : reverse proxy HTTPS local (`tls internal`, ports non privilégiés `8080`/`8443` sur `127.0.0.1`).
- **Frontend** : React + Vite + TypeScript + Tailwind CSS + **React Flow** + Recharts, servi en `nginx-unprivileged`.
- **Backend** : Python **FastAPI** + WebSockets (`/ws/tenant`) + SQLAlchemy (SQLite par défaut, migrable PostgreSQL) + bcrypt + JWT HttpOnly + chiffrement Fernet des clés API.
- **LiteLLM** (`infra/litellm/config.yaml`) : passerelle OpenAI `/v1` préconfigurée pour brancher directement **VS Code / Continue / Cline**.
- **Qdrant** (`infra/qdrant/config.yaml`) : base vectorielle hors-ligne, modèle d’embeddings par défaut **`BAAI/bge-m3`** (1024 dimensions, distance Cosine).
- **n8n** *(optionnel)* : workflows métiers ERP Odoo / mails / tâches planifiées sous le profil Docker `automation`.
- **Sécurité Docker** : réseau `tekhnica_internal` avec `internal: true` (zéro accès Internet sortant), `read_only: true`, `tmpfs`, `cap_drop: [ALL]`, `no-new-privileges:true`, utilisateurs non-root, compatible **Docker rootless**.

---

## Lancement rapide avec Docker Compose

```bash
cp .env.example .env
# Pensez à personnaliser SECRET_KEY, ENCRYPTION_KEY et LITELLM_MASTER_KEY

# Linux / macOS
./scripts/start.sh

# Avec n8n (profil automation) et accès aux moteurs Ollama/llama.cpp sur l'hôte
./scripts/start.sh --with-n8n --host-llm
```

Sous Windows (PowerShell) :

```powershell
.\scripts\start.ps1
# Optionnel : .\scripts\start.ps1 -WithN8n -HostLlm
```

URLs locales (via Caddy HTTPS) :
- Interface web : `https://localhost:8443`
- Documentation Swagger FastAPI : `https://localhost:8443/docs`
- Passerelle LiteLLM compatible OpenAI : `https://localhost:8443/litellm/v1`
- n8n *(si activé avec `--with-n8n`)* : `https://localhost:8443/n8n/`

---

## Lancer en développement local (sans Docker)

### 1. Backend FastAPI
```bash
cd backend
python -m venv .venv
# Windows : .venv\Scripts\activate   |   Linux/macOS : source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```
API docs : `http://127.0.0.1:8000/docs`.

### 2. Frontend React + Vite
```bash
cd frontend
npm install
npm run dev
```
Interface : `http://localhost:5173` (proxy automatique vers `/api` et `/ws`).

---

## Brancher un vrai serveur `llama.cpp` ou `Ollama`

1. Démarrez votre moteur local :
   - **Ollama** : `ollama serve` (port `11434`, expose `/v1/models` et `/v1/chat/completions`) puis `ollama pull qwen2.5-coder:14b`.
   - **llama.cpp** : `./llama-server -m modele.gguf --host 0.0.0.0 --port 8081` (expose `/v1`).
2. Dans Tekhnica AI Cockpit, ouvrez **Connecteurs IA** (`/connectors`).
3. Choisissez le preset `Ollama` ou `llama.cpp`, décochez *Mode simulation démo*, renseignez l’URL (ex. `http://localhost:11434/v1` ou `http://host.docker.internal:11434/v1` en Docker avec `docker-compose.host-llm.yml`).
4. Cliquez sur **Tester la connexion** pour interroger `/v1/models` et mettre à jour la santé du connecteur.
5. Depuis une chaîne (`/chains/:id`), cliquez sur un bloc ou sur le bouton **Connecteur** pour rebrancher la chaîne sans recréer le graphe.

---

## Brancher VS Code / Continue / Cline via LiteLLM

```json
{
  "apiBase": "https://localhost:8443/litellm/v1",
  "model": "tekhnica-coder",
  "embeddingModel": "bge-m3",
  "apiKey": "VOTRE_LITELLM_MASTER_KEY"
}
```

---

## Tests automatisés (cloisonnement multi-tenant & Chef)

```bash
cd backend
pytest -v
```

Les tests vérifient :
- Le blocage des requêtes non authentifiées (`401`).
- L’isolation stricte entre Entreprise Alpha et Entreprise Beta (`403`).
- Le déploiement depuis le catalogue (5 presets).
- Le flux complet du **Chef Orchestrateur** (proposition Avant/Après → validation → incrément de version → rollback 1 clic).
- La confidentialité des journaux (zéro prompt brut stocké dans `AuditLog`).

---

## Déploiement Docker Rootless (recommandé en production)

```bash
# Installer Docker rootless côté hôte puis vérifier :
docker context show   # rootless
docker compose up -d --build
```
Aucun conteneur n’utilise de port `< 1024`, aucun montage `/var/run/docker.sock` n’est requis, et les volumes sont prêts pour des UID/GID non-root (`1000` / `10001`).

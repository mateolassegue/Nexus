"""Suite complète de tests d'intégration & sécurité — Tekhnica AI Cockpit (Backend).

Couvre :
- Santé API, Swagger /openapi.json, en-têtes de sécurité
- Auth bcrypt + JWT HttpOnly + déconnexion + compte désactivé bloqué
- Isolation multi-tenant stricte (Alpha vs Beta sur toutes les routes REST + cross-tenant connector_id bloqué)
- WebSocket /ws/tenant : refus sans auth (4401), refus cross-tenant (4403), connexion légitime OK
- Connecteur réel OpenAI-compatible (/v1/models et /v1/embeddings) via serveur HTTP local éphémère
- Validation d'URL (rejet file:// / ftp://), chiffrement/masquage des clés API, sync santé, détachement à la suppression
- Chaînes : CRUD, versions, rollback 1 clic, diagnostic, retest nœud, failover, remplacement connecteur, simulation run
- Catalogue global : 5 presets, déploiement tenant, CRUD admin (créer / modifier / supprimer)
- Chef Orchestrateur : diagnostic/panne, remplacement modèle, prompt concis, ajout étape, suppression étape, température, refus, validation & rollback
- NAS & RAG : path traversal bloqué (`..`, `\\`), nom collection Qdrant validé, stub BGE-M3 1024 dim, confidentialité logs
- Admin plateforme : CRUD entreprises et CRUD utilisateurs par entreprise
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import tempfile
import threading
import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
_tmp_policy = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
_tmp_policy.close()
os.unlink(_tmp_policy.name)
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}"
os.environ["RESOURCE_POLICY_PATH"] = _tmp_policy.name
os.environ["COOKIE_SECURE"] = "false"
os.environ["DEMO_MODE"] = "true"
os.environ["SEED_DEMO_DATA"] = "true"
os.environ["CLEAN_START"] = "false"
os.environ["EMBEDDING_MODEL"] = "BAAI/bge-m3"
os.environ["EMBEDDING_DIMENSION"] = "1024"
os.environ["EMBEDDING_ENDPOINT"] = "http://127.0.0.1:9/v1"

from app.main import app  # noqa: E402


class _MockOpenAIHandler(BaseHTTPRequestHandler):
    """Serveur OpenAI-compatible minimal pour tester les vrais appels httpx."""

    def do_GET(self):
        if self.path == "/v1/models":
            body = json.dumps({
                "object": "list",
                "data": [
                    {"id": "qwen2.5-coder:14b", "object": "model"},
                    {"id": "BAAI/bge-m3", "object": "model"},
                ],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        if self.path == "/v1/embeddings":
            body = json.dumps({
                "data": [{"embedding": [0.01] * 1024, "index": 0}],
                "model": "BAAI/bge-m3",
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        return


@pytest.fixture(scope="module")
def mock_openai_url():
    server = HTTPServer(("127.0.0.1", 0), _MockOpenAIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}/v1"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c
    try:
        os.unlink(_tmp.name)
    except OSError:
        pass


def _login(client: TestClient, email: str, password: str):
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("cache-control") == "no-store"
    assert resp.headers.get("x-content-type-options") == "nosniff"
    return resp.json()


def test_health_and_openapi(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["embedding_model"] == "BAAI/bge-m3"
    assert r.json()["offline_ready"] is True

    spec = client.get("/openapi.json")
    assert spec.status_code == 200
    paths = spec.json()["paths"]
    assert "/api/auth/login" in paths
    assert "/api/tenants/{tenant_id}/users" in paths
    assert "/api/rag/test-embedding" in paths
    assert "/api/chains/{chain_id}/chef/propose" in paths


def test_auth_flow_and_unauthenticated_blocked(client):
    client.cookies.clear()
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/chains").status_code == 401
    assert client.get("/api/connectors").status_code == 401
    assert client.get("/api/tenants/current/nas").status_code == 401
    assert client.get("/api/catalog").status_code == 401
    assert client.get("/api/rag/status").status_code == 401

    bad = client.post("/api/auth/login", json={"email": "operateur@alpha-elec.local", "password": "wrong"})
    assert bad.status_code == 401

    me = _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    assert me["email"] == "operateur@alpha-elec.local"
    assert client.get("/api/auth/me").status_code == 200

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_strict_multi_tenant_isolation(client):
    alpha = _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    assert alpha["tenant_id"] == "tenant-alpha"

    chains_alpha = client.get("/api/chains").json()
    assert len(chains_alpha) == 2
    assert all(c["tenant_id"] == "tenant-alpha" for c in chains_alpha)

    # Tentatives de lecture / écriture inter-entreprises toutes bloquées (403)
    assert client.get("/api/chains/chain-beta-erp").status_code == 403
    assert client.delete("/api/chains/chain-beta-erp").status_code == 403
    assert client.get("/api/chains/chain-beta-erp/diagnostics").status_code == 403
    assert client.get("/api/chains/chain-beta-erp/versions").status_code == 403
    assert client.get("/api/chains/chain-beta-erp/chef/history").status_code == 403
    assert client.get("/api/chains?tenant_id=tenant-beta").status_code == 403
    assert client.get("/api/connectors?tenant_id=tenant-beta").status_code == 403
    assert client.get("/api/tenants/current/nas?tenant_id=tenant-beta").status_code == 403
    assert client.get("/api/tenants/current/dashboard?tenant_id=tenant-beta").status_code == 403
    assert client.get("/api/rag/audit-logs?tenant_id=tenant-beta").status_code == 403
    assert client.get("/api/tenants").status_code == 403
    assert client.get("/api/tenants/tenant-beta/users").status_code == 403

    # Interdit de référencer un connector_id appartenant à Beta dans une chaîne Alpha
    cross_node = [{
        "id": "evil-1",
        "type": "agentNode",
        "position": {"x": 0, "y": 0},
        "data": {"label": "Cross", "node_type": "agent", "role": "x", "connector_id": "conn-beta-litellm", "status": "operational", "metrics": {}},
    }]
    assert client.post("/api/chains", json={"name": "Cross", "nodes": cross_node, "edges": []}).status_code == 403

    # Alpha ne peut pas modifier un connecteur Beta
    assert client.put("/api/connectors/conn-beta-litellm", json={"name": "Hijack"}).status_code == 403
    assert client.post("/api/connectors/conn-beta-litellm/test").status_code == 403
    assert client.delete("/api/connectors/conn-beta-litellm").status_code == 403

    # Beta isolé
    beta = _login(client, "ingenieur@beta-erp.local", "BetaDemo2026!")
    assert beta["tenant_id"] == "tenant-beta"
    assert [c["id"] for c in client.get("/api/chains").json()] == ["chain-beta-erp"]
    assert client.get("/api/chains/chain-alpha-stm32").status_code == 403


def test_websocket_tenant_isolation(client):
    client.cookies.clear()
    # Non authentifié -> fermé 4401
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/tenant"):
            pass

    # Authentifié Alpha -> autorisé sur tenant-alpha
    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    with client.websocket_connect("/ws/tenant?tenant_id=tenant-alpha") as ws:
        msg = ws.receive_json()
        assert msg == {"type": "connected", "channel": "tenant-alpha"}

    # Alpha bloqué sur tenant-beta (4403)
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/tenant?tenant_id=tenant-beta") as ws:
            ws.receive_json()


def test_real_openai_connector_and_rag_embedding(client, mock_openai_url):
    _login(client, "ingenieur@beta-erp.local", "BetaDemo2026!")

    # URL au schéma interdit rejetée
    bad_url = client.post("/api/connectors", json={
        "name": "Bad",
        "connector_type": "openai_custom",
        "base_url": "file:///etc/passwd",
        "default_model": "x",
        "is_simulated": False,
    })
    assert bad_url.status_code == 400

    # Création d'un vrai connecteur HTTP local avec clé API masquée
    created = client.post("/api/connectors", json={
        "name": "Mock Ollama Local",
        "connector_type": "ollama",
        "base_url": mock_openai_url,
        "api_key": "sk-secret-key-123456",
        "default_model": "qwen2.5-coder:14b",
        "is_simulated": False,
    })
    assert created.status_code == 201
    conn = created.json()
    assert conn["has_api_key"] is True
    assert "123456" not in (conn["api_key_masked"] or "")

    # Test réel /v1/models
    test_res = client.post(f"/api/connectors/{conn['id']}/test")
    assert test_res.status_code == 200
    body = test_res.json()
    assert body["status"] == "online", body
    assert "qwen2.5-coder:14b" in body["models"]
    assert "BAAI/bge-m3" in body["models"]

    # Nettoyage + test détachement sur une chaîne
    ch = client.post("/api/chains", json={
        "name": "Chain Connector Sync",
        "nodes": [{
            "id": "n1",
            "type": "agentNode",
            "position": {"x": 0, "y": 0},
            "data": {"label": "A", "node_type": "agent", "role": "r", "connector_id": conn["id"], "status": "operational", "metrics": {}},
        }],
        "edges": [],
    }).json()
    assert client.delete(f"/api/connectors/{conn['id']}").status_code == 204
    detached = client.get(f"/api/chains/{ch['id']}").json()
    assert detached["status"] == "down"
    assert detached["nodes"][0]["data"]["connector_id"] == ""
    assert client.delete(f"/api/chains/{ch['id']}").status_code == 204

    # Test endpoint BGE-M3 (mode stub démo hors Docker) + confidentialité logs
    secret_phrase = "CONFIDENTIEL_BGE_M3_XYZ"
    emb = client.post("/api/rag/test-embedding", json={"sample_text": secret_phrase})
    assert emb.status_code == 200
    assert emb.json()["ok"] is True
    assert emb.json()["dimension"] == 1024
    logs = client.get("/api/rag/audit-logs").json()
    assert all(secret_phrase not in (l.get("detail") or "") for l in logs)


def test_nas_validation_and_qdrant_status(client):
    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    nas = client.get("/api/tenants/current/nas").json()
    assert nas["qdrant"]["embedding"]["model"] == "BAAI/bge-m3"
    assert nas["mount_check"]["reachable"] is True

    # Path traversal bloqué
    assert client.put("/api/tenants/current/nas", json={
        "nas_host": "nas.local",
        "nas_mount_path": "/mnt/nas/../etc",
        "nas_protocol": "NFSv4",
    }).status_code == 400

    assert client.put("/api/tenants/current/nas", json={
        "nas_host": "nas.local",
        "nas_mount_path": "/mnt/nas/alpha-electronique",
        "qdrant_collection": "bad collection name!!",
    }).status_code == 400

    assert client.post("/api/tenants/current/nas/test").status_code == 200


def test_chains_diagnostics_failover_replace_and_simulate(client):
    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    diag = client.get("/api/chains/chain-alpha-stm32/diagnostics").json()
    assert diag["status"] == "down"
    assert diag["issues_count"] == 1

    # Retest du nœud vLLM simulé en panne -> reste down
    rt = client.post("/api/chains/chain-alpha-stm32/nodes/a1-audit/test").json()
    assert rt["node_status"] == "down"

    # Remplacement connecteur en masse (vLLM -> Ollama)
    rep = client.post("/api/chains/chain-alpha-stm32/replace-connector", json={
        "old_connector_id": "conn-alpha-vllm",
        "new_connector_id": "conn-alpha-ollama",
    })
    assert rep.status_code == 200
    assert rep.json()["status"] == "operational"

    # Simulation d'exécution -> incrémente total_executions
    before_exec = rep.json()["total_executions"]
    sim = client.post("/api/chains/chain-alpha-stm32/simulate-run").json()
    assert sim["total_executions"] == before_exec + 1

    # Rollback vers v2 pour restaurer l'état initial
    rb = client.post("/api/chains/chain-alpha-stm32/rollback/2").json()
    assert rb["status"] == "down"


def test_chef_all_intents_apply_reject_and_privacy(client):
    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    cid = "chain-alpha-stm32"

    # 1. Diagnostic panne -> propose failover
    p1 = client.post(f"/api/chains/{cid}/chef/propose", json={"message": "Pourquoi cette chaîne est en panne ?", "use_llm": False}).json()
    assert p1["action_type"] == "modify"
    assert p1["status"] == "pending"
    assert client.post(f"/api/chains/{cid}/chef/{p1['id']}/reject").json()["status"] == "rejected"

    # 2. Ajouter étape avant la sortie -> appliquer
    p2 = client.post(f"/api/chains/{cid}/chef/propose", json={"message": "Ajoute une étape de relecture avant la sortie", "use_llm": False}).json()
    assert p2["action_type"] == "modify"
    assert len(p2["after_snapshot"]["nodes"]) == len(p2["before_snapshot"]["nodes"]) + 1
    assert client.post(f"/api/chains/{cid}/chef/{p2['id']}/apply").json()["status"] == "applied"

    # 3. Supprimer l'étape ajoutée -> appliquer
    p3 = client.post(f"/api/chains/{cid}/chef/propose", json={"message": "Supprime l'étape de relecture", "use_llm": False}).json()
    assert p3["action_type"] == "modify"
    assert client.post(f"/api/chains/{cid}/chef/{p3['id']}/apply").json()["status"] == "applied"

    # 4. Prompt concis
    p4 = client.post(f"/api/chains/{cid}/chef/propose", json={"message": "Rends le prompt de codeur plus concis", "use_llm": False}).json()
    assert p4["action_type"] == "modify"
    assert "concis" in p4["diff_summary"][0]["after"].lower()

    # 5. Température
    p5 = client.post(f"/api/chains/{cid}/chef/propose", json={"message": "Passe la température à 0.35", "use_llm": False}).json()
    assert p5["action_type"] == "modify"
    assert p5["diff_summary"][0]["after"] == "0.35"

    # Confidentialité : aucun texte brut de requête Chef dans AuditLog
    logs = client.get("/api/rag/audit-logs").json()
    for secret in ["Pourquoi cette chaîne est en panne", "Ajoute une étape de relecture", "Passe la température à 0.35"]:
        assert all(secret not in (l.get("detail") or "") for l in logs)

    # Restore v2 proprement
    assert client.post(f"/api/chains/{cid}/rollback/2").status_code == 200


def test_catalog_and_admin_crud(client):
    _login(client, "admin@tekhnica.local", "AdminTekhnica2026!")

    # Catalogue : 5 presets initiaux + CRUD admin
    presets = client.get("/api/catalog").json()
    assert len(presets) == 5
    np = client.post("/api/catalog", json={
        "name": "Preset Test Admin",
        "category": "Ingénierie",
        "short_description": "Test CRUD preset",
        "nodes": [],
        "edges": [],
    }).json()
    assert client.put(f"/api/catalog/{np['id']}", json={"name": "Preset Modifié"}).json()["name"] == "Preset Modifié"
    assert client.delete(f"/api/catalog/{np['id']}").status_code == 204

    # Admin dashboard global
    dash = client.get("/api/tenants/current/dashboard").json()
    assert dash["scope"] == "platform"
    assert len(dash["tenants"]) == 2

    # Admin CRUD tenant + user + désactivation bloquée au login
    t = client.post("/api/tenants", json={
        "name": "Gamma Robotique",
        "slug": "gamma-robo",
        "industry": "Robotique",
        "nas_mount_path": "/mnt/nas/gamma-robotique",
    }).json()
    u = client.post(f"/api/tenants/{t['id']}/users", json={
        "email": "ops@gamma-robo.local",
        "full_name": "Lucie Test",
        "password": "GammaPassword2026!",
    }).json()
    assert len(client.get(f"/api/tenants/{t['id']}/users").json()) == 1

    # Désactive l'utilisateur et vérifie qu'il ne peut plus se connecter
    assert client.patch(f"/api/tenants/{t['id']}/users/{u['id']}", json={"is_active": False}).json()["is_active"] is False
    assert client.post("/api/auth/login", json={"email": "ops@gamma-robo.local", "password": "GammaPassword2026!"}).status_code == 401

    # Re-login admin & suppression propre
    _login(client, "admin@tekhnica.local", "AdminTekhnica2026!")
    assert client.delete(f"/api/tenants/{t['id']}/users/{u['id']}").status_code == 204
    assert client.delete(f"/api/tenants/{t['id']}").status_code == 204


def test_dynamic_two_environments_and_port_fallback(client):
    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")

    # 1. Lecture des 2 environnements dynamiques + compatibilité modèles + réseau
    r = client.get("/api/cluster/resources")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["memory_env"]["mode"] == "auto"
    assert data["storage_env"]["mode"] == "auto"
    assert data["memory_env"]["ram_total_gb"] > 0
    assert data["storage_env"]["disk_total_gb"] > 0
    assert data["storage_env"]["counts"]["enterprise_templates"] >= 16
    assert data["network"]["active_port"] > 0
    assert len(data["model_compatibility"]) >= 5

    # 2. Validation : mode manual sans plafond rejeté (400)
    bad = client.put("/api/cluster/resources", json={"memory_mode": "manual"})
    assert bad.status_code == 400

    # 3. Passage en mode manuel pour Mémoire (6 Go) et Stockage (25 Go)
    upd = client.put(
        "/api/cluster/resources",
        json={
            "memory_mode": "manual",
            "memory_manual_limit_gb": 6.0,
            "storage_mode": "manual",
            "storage_manual_limit_gb": 25.0,
        },
    )
    assert upd.status_code == 200, upd.text
    u_data = upd.json()
    assert u_data["memory_env"]["mode"] == "manual"
    assert u_data["memory_env"]["manual_limit_gb"] == 6.0
    assert u_data["memory_env"]["effective_budget_gb"] <= 6.0
    assert u_data["storage_env"]["mode"] == "manual"
    assert u_data["storage_env"]["manual_limit_gb"] == 25.0
    assert u_data["storage_env"]["effective_budget_gb"] <= 25.0

    # Un modèle de 18.5 Go doit être marqué 'too_large' sous un plafond de 6 Go
    moe = next(m for m in u_data["model_compatibility"] if m["id"] == "qwen3:30b-a3b")
    assert moe["fits_memory_budget"] is False
    assert moe["tier"] == "too_large"

    # 4. Retour en mode auto dynamique
    back = client.put(
        "/api/cluster/resources",
        json={"memory_mode": "auto", "storage_mode": "auto"},
    )
    assert back.status_code == 200
    assert back.json()["memory_env"]["mode"] == "auto"
    assert back.json()["storage_env"]["mode"] == "auto"

    # 5. Test du sélecteur automatique de premier port libre dans nexus.py
    import importlib.util
    import socket
    from pathlib import Path

    nexus_py = Path(__file__).resolve().parents[2] / "nexus.py"
    spec = importlib.util.spec_from_file_location("nexus_launcher", str(nexus_py))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    # Occupe volontairement un port et vérifie la bascule sur le suivant
    busy_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    busy_sock.bind(("127.0.0.1", 0))
    busy_sock.listen(1)
    busy_port = busy_sock.getsockname()[1]

    free_probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    free_probe.bind(("127.0.0.1", 0))
    expected_free = free_probe.getsockname()[1]
    free_probe.close()

    try:
        chosen = mod.select_first_free_port("127.0.0.1", [busy_port, expected_free])
        assert chosen == expected_free
    finally:
        busy_sock.close()
        try:
            os.unlink(_tmp_policy.name)
        except OSError:
            pass


def test_clean_start_and_guided_onboarding(client):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.database import Base
    from app.models import AgentChain, Preset, User
    from app.seed import seed_database

    # 1. Vérifie que clean_start=True crée 0 chaîne et garde les utilisateurs + presets
    mem_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=mem_engine)
    MemSession = sessionmaker(bind=mem_engine)
    sdb = MemSession()
    try:
        seed_database(sdb, clean_start=True)
        assert sdb.query(User).count() == 3
        assert sdb.query(Preset).count() == 5
        assert sdb.query(AgentChain).count() == 0
    finally:
        sdb.close()

    # 2. Vérifie les routes d'onboarding (analyse -> proposition orchestrateur -> activation -> reset)
    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    onb = client.get("/api/cluster/onboarding")
    assert onb.status_code == 200, onb.text
    odata = onb.json()
    assert odata["recommended_orchestrator"]["id"] in ("lfm3:1.7b", "qwen3.5:4b", "qwen3.5:9b-q4_K_M", "mistral-small:24b")
    assert len(odata["orchestrator_candidates"]) >= 4
    assert len(odata["starter_intents"]) >= 4

    act = client.post("/api/cluster/onboarding/orchestrator", json={"model": "lfm3:1.7b", "mode": "auto"})
    assert act.status_code == 200, act.text
    assert act.json()["ok"] is True
    assert act.json()["onboarding"]["configured_orchestrator"] == "lfm3:1.7b"
    assert act.json()["onboarding"]["orchestrator_mode"] == "auto"

    rst = client.delete("/api/cluster/onboarding/orchestrator")
    assert rst.status_code == 200
    assert rst.json()["ok"] is True
    try:
        os.unlink(_tmp_policy.name)
    except OSError:
        pass


def test_perf_memory_boss_scoring_and_elastic_scaling():
    from app.services.resource_manager import (
        evaluate_elastic_boss_action,
        score_orchestrator_candidates,
        set_configured_orchestrator,
    )

    disk = {"remaining_gb": 200.0}

    def _mem(eff: float, gpu: float = 0.0):
        return {
            "effective_budget_gb": eff,
            "gpu_total_gb": gpu,
            "gpu_free_gb": gpu,
            "models_vram_gb": 0.0,
            "is_unified_memory": False,
        }

    # 1. Sélection pure perf/mémoire selon la taille de la machine
    rec_small = next(c["id"] for c in score_orchestrator_candidates(_mem(5.0), disk, set(), set()) if c["recommended"])
    rec_mid = next(c["id"] for c in score_orchestrator_candidates(_mem(12.0, 12.0), disk, set(), set()) if c["recommended"])
    rec_l4 = next(c["id"] for c in score_orchestrator_candidates(_mem(50.0, 22.5), disk, set(), set()) if c["recommended"])
    rec_pro = next(c["id"] for c in score_orchestrator_candidates(_mem(80.0, 64.0), disk, set(), set()) if c["recommended"])
    assert rec_small == "lfm3:1.7b"
    assert rec_mid == "qwen3.5:4b"
    assert rec_l4 == "qwen3.5:9b-q4_K_M"
    assert rec_pro == "mistral-small:24b"

    # 2. Indépendant de ce qui est déjà installé !
    rec_l4_with_installed = next(
        c["id"]
        for c in score_orchestrator_candidates(_mem(50.0, 22.5), disk, {"lfm3:1.7b"}, set())
        if c["recommended"]
    )
    assert rec_l4_with_installed == rec_l4

    # 3. Boss Élastique : rétrogradation immédiate si un gros ouvrier (18.5 Go) a besoin du GPU 22.5 Go
    set_configured_orchestrator("qwen3.5:9b-q4_K_M", mode="auto", nominal_model="qwen3.5:9b-q4_K_M")
    res_l4 = {"memory_env": _mem(50.0, 22.5), "storage_env": disk}
    down = evaluate_elastic_boss_action(res_l4, [], [], required_worker_gb=18.5)
    assert down["action"] == "downgrade"
    assert down["from_model"] == "qwen3.5:9b-q4_K_M"
    assert down["to_model"] in ("qwen3.5:4b", "lfm3:1.7b")
    assert down["freed_gb"] > 0

    # 4. Hystérésis : après rétrogradation immédiate, pas de ping-pong avant 120s, mais OK avec force_upgrade
    set_configured_orchestrator(down["to_model"], mode="auto", nominal_model="qwen3.5:9b-q4_K_M", scale_reason=down["reason"], scaled=True)
    no_pingpong = evaluate_elastic_boss_action(res_l4, [], [], required_worker_gb=0.0, force_upgrade=False)
    assert no_pingpong["action"] == "none"

    up = evaluate_elastic_boss_action(res_l4, [], [], required_worker_gb=0.0, force_upgrade=True)
    assert up["action"] == "upgrade"
    assert up["to_model"] == "qwen3.5:9b-q4_K_M"

    # Nettoyage
    set_configured_orchestrator(None)
    try:
        os.unlink(_tmp_policy.name)
    except OSError:
        pass


def test_multi_agent_intent_routing_and_vram_relay_helpers():
    from app.models import AgentChain
    from app.routers.inbound_api import _select_best_chain_for_prompt
    from app.services.chain_runner import _is_active_boss, _next_agent_model
    from app.services.resource_manager import set_configured_orchestrator

    ch_code = AgentChain(
        id="c-code",
        tenant_id="t1",
        name="Chaîne Code & Debug Local",
        category="Développement & IT",
        description="Génération, correction Python et audit code",
        status="operational",
        nodes=[{"id": "n1", "data": {"label": "Codeur Senior", "node_type": "agent", "role": "code python", "model": "qwen2.5-coder:14b"}}],
        edges=[],
    )
    ch_rag = AgentChain(
        id="c-rag",
        tenant_id="t1",
        name="Support Client RAG 24/7",
        category="Support Client & SAV",
        description="Réponses clients sourcées sur documents internes",
        status="operational",
        nodes=[{"id": "n2", "data": {"label": "Agent Support RAG", "node_type": "agent", "role": "ticket client", "model": "qwen3.5:4b"}}],
        edges=[],
    )
    ch_erp = AgentChain(
        id="c-erp",
        tenant_id="t1",
        name="Automatisation ERP Odoo & Mails",
        category="Industrie, CAO & ERP",
        description="Tri commandes fournisseurs et brouillons Odoo",
        status="operational",
        nodes=[{"id": "n3", "data": {"label": "Préparation Odoo", "node_type": "agent", "role": "erp odoo commandes", "model": "qwen3.5:4b"}}],
        edges=[],
    )

    chains = [ch_code, ch_rag, ch_erp]
    assert _select_best_chain_for_prompt(chains, "Corrige ce bug Python dans mon script").id == "c-code"
    assert _select_best_chain_for_prompt(chains, "Réponds à ce ticket support client").id == "c-rag"
    assert _select_best_chain_for_prompt(chains, "Prépare un brouillon de commande Odoo ERP").id == "c-erp"

    # Vérifie le lookahead Relais VRAM + détection dynamique du Boss configuré
    ordered = [
        {"id": "a", "data": {"node_type": "agent", "model": "qwen2.5-coder:14b"}},
        {"id": "b", "data": {"node_type": "agent", "model": "deepseek-r1:14b"}},
        {"id": "c", "data": {"node_type": "output"}},
    ]
    assert _next_agent_model(ordered, 0, {}) == "deepseek-r1:14b"
    assert _next_agent_model(ordered, 1, {}) == ""

    set_configured_orchestrator("qwen3.5:9b-q4_K_M", mode="auto")
    assert _is_active_boss("qwen3.5:9b-q4_K_M") is True
    assert _is_active_boss("deepseek-r1:14b") is False
    set_configured_orchestrator(None)
    try:
        os.unlink(_tmp_policy.name)
    except OSError:
        pass


def test_ecosystem_10_tiers_and_10_agents(client):
    from app.data.ecosystem_presets import detect_hardware_tier

    # Vérifie le mapping sur la gamme complète (du Mini-PC 8 Go jusqu'à la station 10 000 €)
    assert detect_hardware_tier(5.0, 0.0)["id"] == "T1"
    assert detect_hardware_tier(9.0, 0.0)["id"] == "T2"
    assert detect_hardware_tier(15.0, 8.0)["id"] == "T3"
    assert detect_hardware_tier(20.0, 12.0)["id"] == "T4"
    assert detect_hardware_tier(25.0, 16.0)["id"] == "T5"
    assert detect_hardware_tier(50.0, 22.5)["id"] == "T6"
    assert detect_hardware_tier(28.0, 0.0, is_unified_memory=True)["id"] == "T7"
    assert detect_hardware_tier(50.0, 48.0)["id"] == "T8"
    assert detect_hardware_tier(96.0, 0.0, is_unified_memory=True)["id"] == "T9"
    assert detect_hardware_tier(180.0, 96.0)["id"] == "T10"

    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    eco_t1 = client.get("/api/catalog/ecosystem?tier=T1")
    assert eco_t1.status_code == 200, eco_t1.text
    d1 = eco_t1.json()
    assert len(d1["hardware_tiers"]) == 10
    assert d1["agents_count"] >= 11
    assert any(a["key"] == "agent-web-search" for a in d1["agents"])
    coder_t1 = next(a for a in d1["agents"] if a["key"] == "agent-coder")
    assert coder_t1["recommended_model"] == "qwen2.5-coder:1.5b"

    eco_t10 = client.get("/api/catalog/ecosystem?tier=T10").json()
    coder_t10 = next(a for a in eco_t10["agents"] if a["key"] == "agent-coder")
    legal_t10 = next(a for a in eco_t10["agents"] if a["key"] == "agent-legal")
    assert coder_t10["recommended_model"] == "qwen2.5-coder:32b"
    assert legal_t10["recommended_model"] == "llama3.3:70b"

    # Déploiement 1-clic d'un agent adapté au palier T6 puis nettoyage
    dep = client.post("/api/catalog/ecosystem/agents/agent-finance-json/deploy?tier=T6")
    assert dep.status_code == 201, dep.text
    dd = dep.json()
    assert dd["tier"] == "T6"
    assert dd["model"] == "qwen3.5:9b-q4_K_M"
    assert "json_strict" in dd["skills"]
    assert client.delete(f"/api/chains/{dd['id']}").status_code == 204


def test_tier_adapted_templates_disk_quota_and_launcher_vram(client):
    import importlib.util
    from pathlib import Path
    from app.data.enterprise_library import ENTERPRISE_CHAIN_TEMPLATES, resolve_template_for_tier

    # 1. Les templates d'entreprise doivent s'adapter au palier T1..T10 (plus figés sur 3b/4b)
    dev_tpl = next(t for t in ENTERPRISE_CHAIN_TEMPLATES if t["key"] == "dev-code")
    res_t1 = resolve_template_for_tier(dev_tpl, "T1")
    res_t6 = resolve_template_for_tier(dev_tpl, "T6")
    assert res_t1["preferred_model"] == "qwen2.5-coder:1.5b"
    assert res_t6["preferred_model"] == "qwen2.5-coder:32b"
    assert res_t6["resolved_agents"][1]["model"] == "deepseek-r1:14b"
    assert "code_gen" in res_t6["resolved_agents"][0]["skills"]
    assert res_t6["embedding_model"] == "bge-m3"

    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")

    # 2. L'endpoint /api/catalog/enterprise-templates?tier=T6 renvoie des modèles T6 adaptés
    tpls_t6 = client.get("/api/catalog/enterprise-templates?tier=T6")
    assert tpls_t6.status_code == 200, tpls_t6.text
    dev_api = next(t for t in tpls_t6.json() if t["key"] == "dev-code")
    assert dev_api["preferred_model"] == "qwen2.5-coder:32b"
    assert dev_api["tier_id"] == "T6"

    # 3. Contrôle strict du quota disque (HTTP 507 si modèle > quota manuel)
    client.put(
        "/api/cluster/resources",
        json={"storage_mode": "manual", "storage_manual_limit_gb": 2.0},
    )
    pull_denied = client.post("/api/cluster/models/pull", json={"model": "mistral-small:24b"})
    assert pull_denied.status_code == 507, pull_denied.text
    client.put("/api/cluster/resources", json={"storage_mode": "auto"})

    # 4. Le bilan stockage inclut bien l'empreinte runtime de Nexus (`app_runtime_mb`)
    res_data = client.get("/api/cluster/resources").json()
    assert "app_runtime_mb" in res_data["storage_env"]["breakdown"]

    # 5. Le lanceur nexus.py ne doit pas additionner VRAM + RAM pour calculer max_models sur L4 (22.5 Go VRAM)
    nexus_py = Path(__file__).resolve().parents[2] / "nexus.py"
    spec = importlib.util.spec_from_file_location("nexus_launcher_tier", str(nexus_py))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    l4_tier = mod.detect_tier_summary(53.0, 51.2, "NVIDIA L4", 22.5, 22.0)
    assert l4_tier["id"] == "T6"
    assert l4_tier["boss"] == "qwen3.5:9b-q4_K_M"
    assert l4_tier["embed"] == "bge-m3"
    assert l4_tier["max_models"] == 2

    # 6. Vérifie les helpers SSE Open WebUI, meta-tasks, streaming live reasoning_content & filtrage outils natifs
    from app.routers.inbound_api import _is_webui_builtin_tools, _is_webui_meta_task, _sse_chunk, _sse_single_response
    assert _is_webui_meta_task("### Task:\nGenerate a concise, 3-5 word title") is True
    assert _is_webui_meta_task("Écris une fonction Python") is False
    sse_resp = _sse_single_response("Bonjour Nexus", "boss:qwen3.5:9b-q4_K_M->agent-coder@qwen2.5-coder:32b", 10, 5)
    assert sse_resp.media_type == "text/event-stream"
    chunk_r = _sse_chunk("cid-1", 123, "nexus", reasoning="🧭 Analyse...", role="assistant")
    assert '"reasoning_content": "🧭 Analyse..."' in chunk_r
    chunk_c = _sse_chunk("cid-1", 123, "nexus", content="Bonjour")
    assert '"content": "Bonjour"' in chunk_c
    owui_builtin_pack = [
        {"type": "function", "function": {"name": n}}
        for n in ("search_notes", "manage_note", "search_memories", "search_chats", "get_current_timestamp")
    ]
    ide_tools_pack = [
        {"type": "function", "function": {"name": n}}
        for n in ("read_file", "write_file", "run_tests", "grep_search")
    ]
    assert _is_webui_builtin_tools(owui_builtin_pack) is True
    assert _is_webui_builtin_tools(ide_tools_pack) is False

    try:
        os.unlink(_tmp_policy.name)
    except OSError:
        pass


def test_concurrent_vram_coordinator_and_fast_boss_routing():
    import asyncio
    from app.services.boss_router import (
        VramConcurrencyCoordinator,
        fast_pre_route,
        get_parallel_capacity_for_tier,
        needs_exclusive_vram_relay,
    )

    # 1. Pré-routage déterministe 0 ms (libère instantanément le Boss)
    assert fast_pre_route("Lis le fichier main.py", has_tools=True, has_chains=True) == (
        "agent-coder",
        "fast-path:ide-tools",
    )
    assert fast_pre_route("Lance une chaîne multi-agents code puis audit", has_tools=False, has_chains=True) == (
        "chain",
        "fast-path:explicit-chain",
    )
    assert fast_pre_route("donne moi la météo d'aujourd'hui à Lyon", has_tools=False, has_chains=True) == (
        "agent-web-search",
        "fast-path:web-realtime",
    )
    assert fast_pre_route("Écris une fonction Python", has_tools=False, has_chains=True) is None

    # 2. Capacité de parallélisme adaptée au matériel (T1..T10)
    assert get_parallel_capacity_for_tier("T1")["num_parallel"] == 1
    assert get_parallel_capacity_for_tier("T6")["num_parallel"] == 4
    assert get_parallel_capacity_for_tier("T10")["num_parallel"] == 8

    # 3. Cohabitation VRAM vs Relais exclusif selon la capacité GPU réelle
    # Sur L4 (22.5 Go) : Boss 9B (~6.6 Go) + 14B (~9.0 Go) = 15.6 Go <= 85 % -> COHABITATION (parallèle !)
    assert needs_exclusive_vram_relay("qwen3.5:9b-q4_K_M", "qwen3.5:9b-q4_K_M", vram_total_gb=22.5) is False
    assert needs_exclusive_vram_relay("qwen3.5:9b-q4_K_M", "deepseek-r1:14b", vram_total_gb=22.5) is False
    # Sur L4 (22.5 Go) : Boss 9B + 32B (~19.5 Go) -> RELAIS EXCLUSIF (capacité matériel oblige)
    assert needs_exclusive_vram_relay("qwen3.5:9b-q4_K_M", "qwen2.5-coder:32b", vram_total_gb=22.5) is True
    # Sur Station Bi-GPU 48 Go (T8) : Boss 9B + 32B -> COHABITATION (parallèle !)
    assert needs_exclusive_vram_relay("qwen3.5:9b-q4_K_M", "qwen2.5-coder:32b", vram_total_gb=48.0) is False

    # 4. Vérifie la concurrence réelle (shared overlap + exclusive wait/coalesce sans deadlock)
    async def _run_sim():
        coord = VramConcurrencyCoordinator(max_heavy_parallel=2)
        max_shared_overlap = 0
        cur_shared = 0
        max_heavy_overlap = 0
        cur_heavy = 0
        heavy_ran_while_shared = False

        async def shared_job():
            nonlocal cur_shared, max_shared_overlap
            async with coord.acquire(
                "deepseek-r1:14b",
                "qwen3.5:9b-q4_K_M",
                ollama_root="http://127.0.0.1:9",
                vram_total_gb=22.5,
            ) as is_excl:
                assert is_excl is False
                cur_shared += 1
                max_shared_overlap = max(max_shared_overlap, cur_shared)
                await asyncio.sleep(0.05)
                cur_shared -= 1

        async def heavy_job():
            nonlocal cur_heavy, max_heavy_overlap, heavy_ran_while_shared
            async with coord.acquire(
                "qwen2.5-coder:32b",
                "qwen3.5:9b-q4_K_M",
                ollama_root="http://127.0.0.1:9",
                vram_total_gb=22.5,
            ) as is_excl:
                assert is_excl is True
                if cur_shared > 0:
                    heavy_ran_while_shared = True
                cur_heavy += 1
                max_heavy_overlap = max(max_heavy_overlap, cur_heavy)
                await asyncio.sleep(0.05)
                cur_heavy -= 1

        # Lance 3 requêtes partagées + 2 requêtes lourdes (même modèle 32B) EN SIMULTANÉ
        await asyncio.gather(
            shared_job(),
            shared_job(),
            shared_job(),
            heavy_job(),
            heavy_job(),
        )
        assert max_shared_overlap == 3, f"Attendu 3 partagées en parallèle, obtenu {max_shared_overlap}"
        assert max_heavy_overlap == 2, f"Attendu 2 lourdes (même modèle) coalescées, obtenu {max_heavy_overlap}"
        assert heavy_ran_while_shared is False, "Le modèle lourd ne doit jamais interrompre une requête partagée"
        snap = coord.snapshot()
        assert snap["active_shared"] == 0 and snap["active_exclusive"] == 0

    asyncio.run(_run_sim())


def test_user_memory_persistence_and_web_search_helpers(tmp_path):
    from app.services.user_memory import (
        extract_and_update_memory,
        format_memory_prompt_block,
        get_remembered_city,
    )
    from app.services.web_search import extract_city_from_query, is_weather_query

    # 1. Mémoire persistante multi-conversations (nom, ville, note, réinitialisation)
    u1 = extract_and_update_memory("tenant-test-mem", "Bonjour, je m'appelle Matéo et j'habite à Lyon.", base_dir=tmp_path)
    assert any("Matéo" in x for x in u1)
    assert any("Lyon" in x for x in u1)
    assert get_remembered_city("tenant-test-mem", base_dir=tmp_path) == "Lyon"

    u2 = extract_and_update_memory("tenant-test-mem", "Retiens que mon projet principal est Nexus.", base_dir=tmp_path)
    assert any("Nexus" in x for x in u2)

    block, count = format_memory_prompt_block("tenant-test-mem", base_dir=tmp_path)
    assert count == 3
    assert "Matéo" in block and "Lyon" in block and "Nexus" in block

    u3 = extract_and_update_memory("tenant-test-mem", "Efface ma mémoire", base_dir=tmp_path)
    assert "mémoire réinitialisée" in u3
    _, count_after = format_memory_prompt_block("tenant-test-mem", base_dir=tmp_path)
    assert count_after == 0

    # 2. Détection météo & extraction de ville (minuscules, fautes, suivis courts, fallback mémoire)
    assert is_weather_query("donne moi la météo d'aujourd'hui") is True
    assert is_weather_query("écris un script python") is False
    assert extract_city_from_query("donne moi la météo d'aujourd'hui", default_city="Lyon") == "Lyon"
    assert extract_city_from_query("quelle est la météo à Bordeaux ?", default_city="Paris") == "Bordeaux"
    assert extract_city_from_query("quelle météo fait il a londre aujoud’hui", default_city="Paris") == "Londres"
    assert extract_city_from_query("et pour londre ?", default_city="Paris") == "Londres"

    # 3. Relance courte météo + pré-routage énigmes logiques -> agent-reasoner (DeepSeek-R1)
    from app.routers.inbound_api import _resolve_effective_query
    from app.services.boss_router import fast_pre_route
    msgs_wx = [
        {"role": "user", "content": "quelle météo fait il a londre aujoud’hui"},
        {"role": "assistant", "content": "Voici la météo..."},
        {"role": "user", "content": "et pour londre ?"},
    ]
    assert _resolve_effective_query("et pour londre ?", msgs_wx) == "météo et pour londre ?"
    assert fast_pre_route("ok, j’ai combien de mmebre si je me suis fait emputer aucun membre ?") == (
        "agent-reasoner",
        "fast-path:logic-reasoning",
    )
    assert fast_pre_route("si je double le 2eme dans une course, je suis combien si le 3 eme abandonne ?") == (
        "agent-reasoner",
        "fast-path:logic-reasoning",
    )


def test_installer_auto_installs_ollama_and_prereqs(monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    nexus_py = root / "nexus.py"
    spec = importlib.util.spec_from_file_location("nexus_installer_check", str(nexus_py))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    # 1. Vérifie que les scripts d'installation 1-ligne incluent bien l'auto-installation d'Ollama et Node.js
    sh_src = (root / "install-nexus.sh").read_text(encoding="utf-8")
    ps1_src = (root / "install-nexus.ps1").read_text(encoding="utf-8")
    assert "ollama.com/install.sh" in sh_src
    assert "zstd" in sh_src and "pciutils" in sh_src
    assert "nodejs" in sh_src or "nodesource" in sh_src
    assert "Ollama.Ollama" in ps1_src
    assert "OpenJS.NodeJS.LTS" in ps1_src

    # 2. Vérifie les nouvelles options CLI (--install-only, --no-install-deps)
    monkeypatch.setattr(sys, "argv", ["nexus.py", "--install-only", "--no-install-deps"])
    parsed = mod.parse_args()
    assert parsed.install_only is True
    assert parsed.no_install_deps is True

    # 3. Vérifie ensure_ollama_installed() : appelle le script officiel Linux quand ollama est absent
    calls = []
    state = {"installed": False}

    def fake_find():
        return "/usr/local/bin/ollama" if state["installed"] else None

    def fake_run(cmd, check=False, **kwargs):
        calls.append(cmd)
        if any("ollama.com/install.sh" in str(c) for c in cmd):
            state["installed"] = True
        return type("P", (), {"returncode": 0})()

    monkeypatch.setattr(mod, "_find_ollama_bin", fake_find)
    monkeypatch.setattr(mod.platform, "system", lambda: "Linux")
    monkeypatch.setattr(mod, "_ensure_linux_packages", lambda pkgs: calls.append(["pkgs", *pkgs]) or True)
    monkeypatch.setattr(mod.subprocess, "run", fake_run)

    found = mod.ensure_ollama_installed()
    assert found == "/usr/local/bin/ollama"
    assert any(any("ollama.com/install.sh" in str(x) for x in c) for c in calls)


def test_prompt_traces_endpoint_and_multi_tenant_isolation(client):
    from app.database import SessionLocal
    from app.services.prompt_trace import make_trace_step, record_prompt_trace

    # Enregistre une trace multi-modèles sur tenant-alpha avec messages intermédiaires
    with SessionLocal() as sdb:
        tr = record_prompt_trace(
            sdb,
            tenant_id="tenant-alpha",
            actor_email="operateur@alpha-elec.local",
            source="inbound_api",
            prompt_text="Audite ce script Python et propose un correctif",
            final_output="Script audité et corrigé sans faille.",
            chain_id="chain-alpha-stm32",
            chain_name="Chaîne Code & Audit Sécurité",
            route_type="multi_agent_chain",
            tier_id="T6",
            status="completed",
            total_latency_ms=1450,
            total_tokens=420,
            steps=[
                make_trace_step(
                    index=0,
                    node_id="boss-router",
                    label="Boss Orchestrateur",
                    role="boss",
                    model="qwen3.5:9b-q4_K_M",
                    latency_ms=250,
                    input_message="Audite ce script Python et propose un correctif",
                    output_message="Route choisie : Chaîne Code & Audit Sécurité",
                    handoff_label="→ Codeur Senior",
                ),
                make_trace_step(
                    index=1,
                    node_id="a1-coder",
                    label="Codeur Senior",
                    role="agent",
                    model="qwen2.5-coder:32b",
                    latency_ms=700,
                    tokens_in=80,
                    tokens_out=180,
                    tokens_per_sec=45.2,
                    input_message="Audite ce script Python et propose un correctif",
                    output_message="Brouillon de correctif Python généré.",
                    handoff_label="Brouillon transmis",
                ),
                make_trace_step(
                    index=2,
                    node_id="a2-audit",
                    label="Auditeur Sécurité",
                    role="tool",
                    model="deepseek-r1:14b",
                    latency_ms=500,
                    tokens_in=90,
                    tokens_out=70,
                    tokens_per_sec=38.0,
                    input_message="Brouillon de correctif Python généré.",
                    output_message="Script audité et corrigé sans faille.",
                    handoff_label="Réponse finale",
                ),
            ],
        )
        assert tr is not None

    # Alpha voit sa trace complète (modèles, durées, chaîne, messages intermédiaires)
    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    r_alpha = client.get("/api/rag/prompt-traces")
    assert r_alpha.status_code == 200, r_alpha.text
    traces_alpha = r_alpha.json()
    match = next((t for t in traces_alpha if t["id"] == tr.id), None)
    assert match is not None
    assert match["chain_name"] == "Chaîne Code & Audit Sécurité"
    assert match["models_used"] == ["qwen3.5:9b-q4_K_M", "qwen2.5-coder:32b", "deepseek-r1:14b"]
    assert len(match["steps"]) == 3
    assert match["steps"][1]["output_message"] == "Brouillon de correctif Python généré."
    assert match["steps"][2]["input_message"] == "Brouillon de correctif Python généré."

    # Isolation multi-tenant stricte : Beta ne doit PAS voir la trace Alpha
    _login(client, "ingenieur@beta-erp.local", "BetaDemo2026!")
    r_beta = client.get("/api/rag/prompt-traces")
    assert r_beta.status_code == 200
    assert all(t["id"] != tr.id for t in r_beta.json())
    assert client.get("/api/rag/prompt-traces?tenant_id=tenant-alpha").status_code == 403


def test_model_pulls_progress_exposed_in_cluster_status(client):
    from app.services.model_pulls import register_pull_state_for_test

    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    register_pull_state_for_test(
        "qwen3.5:9b-q4_K_M",
        status="downloading",
        stage="Téléchargement des poids...",
        percent=42,
        completed_bytes=int(2.8 * (1024 ** 3)),
        total_bytes=int(6.6 * (1024 ** 3)),
    )
    try:
        r_pulls = client.get("/api/cluster/models/pulls")
        assert r_pulls.status_code == 200
        pulls = r_pulls.json()["pulls"]
        item = next((p for p in pulls if p["model"] == "qwen3.5:9b-q4_K_M"), None)
        assert item is not None
        assert item["status"] == "downloading"
        assert item["percent"] == 42

        r_status = client.get("/api/cluster/status")
        assert r_status.status_code == 200
        st_pulls = r_status.json().get("model_pulls") or []
        assert any(p["model"] == "qwen3.5:9b-q4_K_M" and p["percent"] == 42 for p in st_pulls)
    finally:
        register_pull_state_for_test("qwen3.5:9b-q4_K_M", remove=True)


def test_public_tunnel_and_api_urls_in_network_info(client, monkeypatch):
    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    monkeypatch.setenv("NEXUS_PUBLIC_URL", "https://demo-nexus.trycloudflare.com")
    r_tun = client.get("/api/cluster/tunnel")
    assert r_tun.status_code == 200
    td = r_tun.json()
    assert td["active"] is True
    assert td["public_url"] == "https://demo-nexus.trycloudflare.com"
    assert td["api_base_url"] == "https://demo-nexus.trycloudflare.com/v1"

    r_res = client.get("/api/cluster/resources")
    assert r_res.status_code == 200
    net = r_res.json()["network"]
    assert net["api_url_public"] == "https://demo-nexus.trycloudflare.com/v1"
    assert net["api_url_lan"].endswith("/v1")
    assert net["api_url_local"].endswith("/v1")


def test_live_in_progress_prompt_trace_visible_and_transitions_to_completed(client):
    from app.database import SessionLocal
    from app.services.prompt_trace import finish_live_trace, make_trace_step, start_live_trace, update_live_trace

    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    live_tid = start_live_trace(
        tenant_id="tenant-alpha",
        actor_email="operateur@alpha-elec.local",
        source="inbound_api",
        prompt_text="Explique l'architecture Nexus en direct",
        chain_name="Boss → Agent Synthèse",
        route_type="boss_to_agent",
        tier_id="T6",
        initial_steps=[
            make_trace_step(
                index=0,
                node_id="boss-router",
                label="Boss Orchestrateur",
                role="boss",
                model="qwen3.5:9b-q4_K_M",
                latency_ms=120,
                status="ok",
                input_message="Explique l'architecture Nexus en direct",
                output_message="Route vers Agent Synthèse",
                handoff_label="→ Synthèse",
            ),
            make_trace_step(
                index=1,
                node_id="agent-synth",
                label="Agent Synthèse",
                role="agent",
                model="qwen3.5:9b-q4_K_M",
                status="running",
                input_message="Explique l'architecture Nexus en direct",
                output_message="Génération en cours...",
                handoff_label="Génération...",
            ),
        ],
    )
    # 1. Pendant l'exécution, la trace apparaît immédiatement avec status="running" + état Nexus "active"
    r_live = client.get("/api/rag/prompt-traces")
    assert r_live.status_code == 200
    found_live = next((t for t in r_live.json() if t["id"] == live_tid), None)
    assert found_live is not None
    assert found_live["status"] == "running"
    assert len(found_live["steps"]) == 2
    assert found_live["steps"][1]["status"] == "running"

    from app.services.prompt_trace import get_nexus_activity_summary
    act_running = get_nexus_activity_summary("tenant-alpha", ollama_online=True)
    assert act_running["state"] == "active"
    assert act_running["label"] == "Actif"
    assert "Agent Synthèse" in act_running["detail"]

    # 2. Isolation multi-tenant aussi sur les traces en cours
    _login(client, "ingenieur@beta-erp.local", "BetaDemo2026!")
    r_beta = client.get("/api/rag/prompt-traces")
    assert all(t["id"] != live_tid for t in r_beta.json())

    # 3. À la fin, la trace bascule en "completed" avec le même ID (sans doublon) + état Nexus "replied"
    update_live_trace(
        live_tid,
        upsert_step=make_trace_step(
            index=1,
            node_id="agent-synth",
            label="Agent Synthèse",
            role="agent",
            model="qwen3.5:9b-q4_K_M",
            latency_ms=850,
            status="ok",
            input_message="Explique l'architecture Nexus en direct",
            output_message="Voici l'architecture Nexus.",
            handoff_label="Réponse finale",
        ),
    )
    with SessionLocal() as sdb:
        finish_live_trace(sdb, live_tid, final_output="Voici l'architecture Nexus.", status="completed")

    act_replied = get_nexus_activity_summary("tenant-alpha", ollama_online=True)
    assert act_replied["state"] == "replied"
    assert act_replied["label"] == "Répondu"

    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    r_done = client.get("/api/rag/prompt-traces")
    matches = [t for t in r_done.json() if t["id"] == live_tid]
    assert len(matches) == 1
    assert matches[0]["status"] == "completed"
    assert matches[0]["steps"][1]["status"] == "ok"


def test_vscode_compatibility_cors_headers_developer_role_and_completions(client):
    from app.services.skill_guardrails import normalize_ollama_messages_for_tools

    # 1. Normalisation `role: developer` + blocs `input_text` (VS Code Copilot BYOK / OpenAI SDK v4+)
    norm = normalize_ollama_messages_for_tools([
        {"role": "developer", "content": [{"type": "input_text", "text": "Tu es un assistant VS Code."}]},
        {"role": "user", "content": "Lis main.py"},
    ])
    assert norm[0]["role"] == "system"
    assert norm[0]["content"] == "Tu es un assistant VS Code."

    # 2. CORS preflight depuis un webview VS Code (Continue / Cline / Roo Code)
    opt = client.options(
        "/v1/chat/completions",
        headers={
            "Origin": "vscode-webview://continue-dev-123",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,x-api-key",
        },
    )
    assert opt.status_code == 200
    assert opt.headers.get("access-control-allow-origin") == "vscode-webview://continue-dev-123"

    # 3. Authentification via x-api-key + capacités VS Code dans /v1/models + /v1/completions dans OpenAPI
    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")
    k_resp = client.post("/api/inbound-keys", json={"label": "VS Code Test"})
    assert k_resp.status_code == 201, k_resp.text
    raw_key = k_resp.json()["api_key"]
    key_id = k_resp.json()["id"]
    try:
        m_resp = client.get("/v1/models", headers={"x-api-key": raw_key})
        assert m_resp.status_code == 200, m_resp.text
        nexus_entry = next(m for m in m_resp.json()["data"] if m["id"] == "nexus")
        assert nexus_entry["capabilities"]["tool_calling"] is True
        assert nexus_entry["capabilities"]["streaming"] is True
        assert nexus_entry["capabilities"]["fim"] is True

        spec_paths = client.get("/openapi.json").json()["paths"]
        assert "/v1/completions" in spec_paths
        assert "/v1/chat/completions" in spec_paths
        assert "/v1/responses" in spec_paths
    finally:
        client.delete(f"/api/inbound-keys/{key_id}")


def test_orchestrator_tool_sanitization_and_ide_noise_filtering():
    from app.services.skill_guardrails import (
        extract_openai_tool_calls,
        is_phantom_tool_json_leak,
        normalize_ollama_messages_for_tools,
        sanitize_tools_for_ollama,
        sanitize_user_message_for_model,
        strip_ide_wrapper_tags,
    )

    # 1. Extraction de la vraie demande sous les balises IDE (<current_datetime>, <system_reminder>)
    noisy = (
        "<current_datetime>2026-12-28T21:23:21+01:00</current_datetime>\n\n"
        "salut\n\n"
        "<system_reminder>Rename chat by calling `rename_chat` with automatic: true.</system_reminder>"
    )
    assert strip_ide_wrapper_tags(noisy) == "salut"

    # 2. Suppression d'un <system_reminder> citant un outil absent de `tools`, conservation si présent
    cleaned_absent = sanitize_user_message_for_model(noisy, allowed_tool_names={"read_file", "grep"})
    assert "rename_chat" not in cleaned_absent
    assert "salut" in cleaned_absent
    cleaned_present = sanitize_user_message_for_model(noisy, allowed_tool_names={"read_file", "rename_chat"})
    assert "rename_chat" in cleaned_present

    # 3. Normalisation des outils (format standard + format plat Responses API + filtrage non-function)
    clean_tools, names = sanitize_tools_for_ollama([
        {"type": "function", "function": {"name": "read_file", "description": None, "parameters": None}},
        {"type": "function", "name": "grep", "description": "Search", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}},
        {"type": "web_search_preview"},
    ])
    assert names == {"read_file", "grep"}
    assert len(clean_tools) == 2
    assert clean_tools[0]["function"]["parameters"]["type"] == "object"

    # 4. Fusion des messages system/developer + résolution automatique `tool_name` via `tool_call_id`
    norm = normalize_ollama_messages_for_tools(
        [
            {"role": "developer", "content": "Règle 1"},
            {"role": "system", "content": "Règle 2"},
            {"role": "user", "content": noisy},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "call_42", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\":\"app.py\"}"}}
                ],
            },
            {"role": "tool", "tool_call_id": "call_42", "content": "print('ok')"},
        ],
        allowed_tool_names={"read_file"},
    )
    assert norm[0]["role"] == "system"
    assert "Règle 1" in norm[0]["content"] and "Règle 2" in norm[0]["content"]
    assert "rename_chat" not in norm[1]["content"]
    tool_msg = next(m for m in norm if m["role"] == "tool")
    assert tool_msg["tool_name"] == "read_file"
    assert tool_msg["tool_call_id"] == "call_42"

    # 5. Extraction multi `<tool_call>` Qwen + détection fuite JSON fantôme
    multi = extract_openai_tool_calls(
        {"content": '<tool_call>{"name":"read_file","arguments":{"path":"a.py"}}</tool_call>\n<tool_call>{"name":"grep","arguments":{"q":"foo"}}</tool_call>'},
        allowed_tool_names={"read_file", "grep"},
    )
    assert [tc["function"]["name"] for tc in multi] == ["read_file", "grep"]
    assert is_phantom_tool_json_leak('{"name": "rename_chat", "arguments": {"title": "Hi"}}', {"read_file"}) is True
    assert is_phantom_tool_json_leak('{"name": "read_file", "arguments": {"path": "a.py"}}', {"read_file"}) is False


def test_cluster_and_dashboard_stats_aggregate_prompt_traces(client):
    from app.database import SessionLocal
    from app.services.prompt_trace import make_trace_step, record_prompt_trace

    _login(client, "operateur@alpha-elec.local", "AlphaDemo2026!")

    with SessionLocal() as sdb:
        record_prompt_trace(
            sdb,
            tenant_id="tenant-alpha",
            actor_email="api:vscode-test",
            source="inbound_api",
            prompt_text="Lis main.py",
            final_output="🔧 read_file({\"path\": \"main.py\"})",
            chain_id="agent-coder",
            chain_name="Boss → Codeur Senior",
            route_type="tool_calling",
            tier_id="T6",
            status="completed",
            total_latency_ms=1450,
            total_tokens=420,
            steps=[
                make_trace_step(
                    index=0,
                    node_id="boss-router",
                    label="Boss Orchestrateur",
                    role="boss",
                    model="qwen3.5:9b-q4_K_M",
                    latency_ms=250,
                    input_message="Lis main.py",
                    output_message="Dispatch → Codeur Senior",
                ),
                make_trace_step(
                    index=1,
                    node_id="agent-coder",
                    label="Codeur Senior",
                    role="agent",
                    model="qwen2.5-coder:32b",
                    latency_ms=1200,
                    tokens_in=300,
                    tokens_out=120,
                    tokens_per_sec=38.5,
                    input_message="Lis main.py",
                    output_message="Outil(s) invoqué(s) : read_file()",
                ),
                make_trace_step(
                    index=2,
                    node_id="tool-call-read_file",
                    label="Outil : read_file",
                    role="tool",
                    model="VS Code / OpenAI Tool",
                    latency_ms=0,
                    input_message='{"path": "main.py"}',
                    output_message="Appel outil demandé",
                ),
            ],
        )

    r_dash = client.get("/api/tenants/current/dashboard")
    assert r_dash.status_code == 200, r_dash.text
    dash = r_dash.json()
    assert dash["kpis"]["total_executions"] >= 1
    assert dash["kpis"]["total_tokens"] >= 420
    assert dash["kpis"]["avg_latency_ms"] > 0
    assert len(dash["telemetry_series"]) >= 1

    r_cl = client.get("/api/cluster/status")
    assert r_cl.status_code == 200, r_cl.text
    cl = r_cl.json()
    assert cl["global_tps"] > 0
    assert cl["total_tasks"] >= 1


def test_match_created_ui_agent_only_selects_real_interface_agents():
    from types import SimpleNamespace
    from app.routers.inbound_api import _match_created_ui_agent

    fake_chain = SimpleNamespace(
        id="chain-code",
        name="Chaîne Code & Debug Local (T6)",
        category="Développement & IT",
        description="Code et relecture qualité",
        nodes=[
            {"id": "ag-code", "data": {"node_type": "agent", "label": "Codeur Senior", "model": "qwen2.5-coder:32b", "role": "Génère et corrige du code propre."}},
            {"id": "ag-review", "data": {"node_type": "tool", "label": "Relecteur Qualité", "model": "deepseek-r1:14b", "role": "Vérifie les bugs et la sécurité."}},
        ],
    )
    # Code -> Codeur Senior
    m_code = _match_created_ui_agent([fake_chain], "Corrige cette fonction Python", boss_target="agent-coder")
    assert m_code is not None and m_code[1]["id"] == "ag-code"

    # Audit sécurité -> Relecteur Qualité
    m_sec = _match_created_ui_agent([fake_chain], "Vérifie les failles de sécurité et bugs", boss_target="agent-auditor")
    assert m_sec is not None and m_sec[1]["id"] == "ag-review"

    # Aucun agent commercial créé dans l'interface -> None (l'Orchestrateur répond directement sans inventer d'agent)
    m_none = _match_created_ui_agent([fake_chain], "Rédige un email de relance devis B2B", boss_target="agent-sales")
    assert m_none is None


def test_orchestrator_spelling_protection_for_code_paths_and_urls():
    from app.services.boss_router import (
        _is_valid_spelling_correction,
        protect_code_and_literals,
        restore_code_and_literals,
    )

    raw = "corige le bug dan `backend/app/main.py` et https://example.com/a et ```python\ndef f(): return 1\n```"
    masked, slots = protect_code_and_literals(raw)
    assert len(slots) == 3
    assert "`backend/app/main.py`" not in masked
    assert "https://example.com/a" not in masked
    assert "def f()" not in masked

    # Correction valide préservant tous les marqueurs
    corrected_masked = masked.replace("corige", "corrige").replace("dan ", "dans ")
    assert _is_valid_spelling_correction(masked, corrected_masked, len(slots)) is True
    restored = restore_code_and_literals(corrected_masked, slots)
    assert restored.startswith("corrige le bug dans `backend/app/main.py`")
    assert "https://example.com/a" in restored
    assert "```python\ndef f(): return 1\n```" in restored

    # Garde-fou : rejette si un marqueur a disparu ou si le modèle répond à la question
    assert _is_valid_spelling_correction(masked, "Bonjour voici la réponse", len(slots)) is False

    # Préservation des balises de contexte IDE / fichiers attachés lors du remplacement de la prose
    from app.services.skill_guardrails import replace_user_prose_preserving_wrappers
    from app.services.boss_router import model_fits_vram_with_context

    wrapped = (
        "<ide_opened_file>app.py</ide_opened_file>\n"
        "<ide_selection>def broken(): pass</ide_selection>\n\n"
        "corige cette foncion\n\n"
        "<system_reminder>Call rename_chat</system_reminder>"
    )
    replaced = replace_user_prose_preserving_wrappers(wrapped, "Corrige cette fonction")
    assert "<ide_opened_file>app.py</ide_opened_file>" in replaced
    assert "<ide_selection>def broken(): pass</ide_selection>" in replaced
    assert "Corrige cette fonction" in replaced
    assert "rename_chat" not in replaced

    # Garde-fou VRAM+contexte : 32B @ 8K tient sur L4 22.5 Go (100 % GPU), mais 16K/32K déborderait sur CPU
    assert model_fits_vram_with_context("qwen2.5-coder:32b", 8192, vram_total_gb=22.5) is True
    assert model_fits_vram_with_context("qwen2.5-coder:32b", 16384, vram_total_gb=22.5) is False
    assert model_fits_vram_with_context("qwen2.5-coder:32b", 32768, vram_total_gb=22.5) is False
    assert model_fits_vram_with_context("qwen2.5-coder:14b", 65536, vram_total_gb=22.5) is True
    assert model_fits_vram_with_context("deepseek-r1:14b", 32768, vram_total_gb=22.5) is True
    assert model_fits_vram_with_context("qwen3.5:9b-q4_K_M", 32768, vram_total_gb=22.5) is True
    assert model_fits_vram_with_context("qwen2.5-coder:32b", 32768, vram_total_gb=48.0) is True

    # Paliers num_ctx stables (32K -> 64K sans réallocation KV intermédiaire pour <= 14B) + formatage notifications IDE
    from app.routers.inbound_api import _compute_ollama_num_ctx, _format_trace_prompt_display

    assert _compute_ollama_num_ctx([{"role": "user", "content": "a" * 30000}], model="qwen2.5-coder:14b") == 32768
    assert _compute_ollama_num_ctx([{"role": "user", "content": "a" * 95000}], model="qwen2.5-coder:14b") == 65536
    assert _compute_ollama_num_ctx([{"role": "user", "content": "hello"}], model="qwen2.5-coder:32b") == 8192
    assert _format_trace_prompt_display("<system_notification>\nShell exited 1\n</system_notification>") == "🔔 Notification IDE : Shell exited 1"

    # Extraction robuste d'un appel d'outil contenant des triple-guillemets Python (cas réel qwen2.5-coder:14b)
    from app.services.skill_guardrails import extract_openai_tool_calls

    triple_quote_leak = (
        '```json\n{\n  "name": "write_file",\n  "arguments": {\n    "path": "calculator.py",\n'
        '    "content": """\\"\\"\\"Docstring.\\"\\"\\"\\n\\ndef add(a, b):\\n    return a + b\\n"""\n  }\n}\n```'
    )
    extracted = extract_openai_tool_calls({"content": triple_quote_leak}, allowed_tool_names={"write_file"})
    assert len(extracted) == 1
    assert extracted[0]["function"]["name"] == "write_file"
    parsed_args = json.loads(extracted[0]["function"]["arguments"])
    assert parsed_args["path"] == "calculator.py"
    assert '"""Docstring."""' in parsed_args["content"]

    # Cas réel encore plus vicieux : le modèle fusionne le """ d'ouverture JSON avec la docstring Python
    merged_docstring_leak = (
        '```json\n{\n  "name": "write_file",\n  "arguments": {\n    "path": "inventory.py",\n'
        '    "content": """Gestion de stock."""\nimport sqlite3\n\ndef ok():\n    return True\n"""\n  }\n}\n```'
    )
    extracted2 = extract_openai_tool_calls({"content": merged_docstring_leak}, allowed_tool_names={"write_file"})
    assert len(extracted2) == 1
    parsed_args2 = json.loads(extracted2[0]["function"]["arguments"])
    assert parsed_args2["path"] == "inventory.py"
    assert parsed_args2["content"].startswith('"""Gestion de stock."""')
    assert "import sqlite3" in parsed_args2["content"]

    # Détection des promesses sans appel d'outil & des correctifs collés en chat (tout en respectant « touche à rien »)
    from app.services.skill_guardrails import is_promise_without_tool_call

    assert is_promise_without_tool_call(
        "D'accord, je vais ajouter les fonctionnalités demandées et mettre à jour les tests.",
        "ajoute un filtre ?done=true sur GET /tasks",
        {"read_file", "write_file", "run_command"},
        has_tool_results=False,
    ) is True
    assert is_promise_without_tool_call(
        "Nous devons corriger cela. Voici la correction :\n```python\ndef f(): return 1\n```",
        "corrige orders.py",
        {"read_file", "write_file", "run_command"},
        has_tool_results=True,
    ) is True
    assert is_promise_without_tool_call(
        "D'accord, je vais ajouter les fonctionnalités demandées.\n\n### Modifications\n```python\ndef x(): pass\n```",
        "ajoute un endpoint PATCH /toggle",
        {"read_file", "write_file", "run_command"},
        has_tool_results=True,
    ) is True
    assert is_promise_without_tool_call(
        "Le problème vient du format '12,50 €'. Nous devons modifier la fonction total_revenue pour gérer ce cas.",
        "corrige parse_sales.py jusqu'à ce que pytest passe",
        {"read_file", "write_file", "run_command"},
        has_tool_results=True,
    ) is True
    assert is_promise_without_tool_call(
        "Voici les 3 pires problèmes : MD5, SQLi, connexion non fermée.",
        "c'est propre ca ? touche a rien dis moi juste les 3 pires problemes",
        {"read_file", "write_file", "run_command"},
        has_tool_results=False,
    ) is False


def test_dynamic_autonomous_planner_and_opencode_system_context():
    """Vérifie le planificateur autonome (mode tableau n8n), la préservation head+tail du prompt système et le garde-fou cuda_v12."""
    import asyncio
    from app.routers.inbound_api import _extract_client_system_context
    from app.services.boss_router import fast_pre_route
    from app.services.dynamic_planner import (
        _heuristic_steps_from_prompt,
        _pick_runnable_model_for_agent,
        format_plan_board_summary,
    )

    # 1. Préservation tête + fin d'un long system prompt client (OpenCode / Claude Code Working directory en fin de prompt)
    long_sys = (
        "HEADER_INSTRUCTIONS " + ("x" * 10000) + "\n<env>\nWorking directory: /content/nexus-ide-cli-test\n</env>"
    )
    extracted = _extract_client_system_context([{"role": "system", "content": long_sys}])
    assert "HEADER_INSTRUCTIONS" in extracted
    assert "Working directory: /content/nexus-ide-cli-test" in extracted

    # 2. Routage autonome multi-agents même sans chaîne statique pré-créée (has_chains=False)
    pre = fast_pre_route("Enchaîne en multi-agents : écris un script Python puis audite sa sécurité", has_tools=False, has_chains=False)
    assert pre is not None and pre[0] == "chain"

    # 3. Construction heuristique + adaptation matérielle aux modèles installés sur le PC
    steps = _heuristic_steps_from_prompt("Écris une fonction Python SQL puis fais un audit sécurité OWASP")
    assert len(steps) >= 2
    assert steps[0]["agent"] == "agent-coder"
    assert steps[1]["agent"] == "agent-auditor"

    installed_only_boss = ["qwen3.5:4b", "bge-m3:latest"]
    mdl, note = _pick_runnable_model_for_agent("agent-auditor", "T5", installed_only_boss, "qwen3.5:4b")
    assert mdl == "qwen3.5:4b"
    assert "Boss" in note or "adapté" in note

    installed_with_coder = ["qwen3.5:4b", "qwen2.5-coder:14b", "bge-m3:latest"]
    mdl2, _ = _pick_runnable_model_for_agent("agent-coder", "T5", installed_with_coder, "qwen3.5:4b")
    assert mdl2 == "qwen2.5-coder:14b"

    # 4. Protocole fichier structuré compact (anglais) + dimensionnement + escalade d'outil `need_tool`
    from app.services.dynamic_planner import (
        build_structured_handoff_file,
        compute_size_profile,
        detect_user_language,
        ensure_structured_agent_output,
        extract_structured_body,
        parse_need_tool_request,
    )

    assert detect_user_language("Écris une fonction Python puis audite la sécurité") == "fr"
    assert detect_user_language("Write a Python function and audit security") == "en"
    assert compute_size_profile("Courte demande")["mode"] == "compact"
    assert compute_size_profile("x" * 500)["mode"] == "standard"
    assert compute_size_profile("x" * 1200)["mode"] == "detailed"

    summary = format_plan_board_summary({
        "original_prompt": "ecris code et audit",
        "brief": "Write parameterized Python code then run OWASP security audit",
        "user_lang": "fr",
        "size_mode": "compact",
        "tier": "T5",
        "boss_model": "qwen3.5:4b",
        "steps": [
            {"index": 0, "agent_key": "agent-coder", "label": "Agent Codeur", "model": "qwen2.5-coder:14b", "objective": "Write code", "tools": [], "next_agent": "agent-auditor"},
            {"index": 1, "agent_key": "agent-auditor", "label": "Auditeur Sécurité", "model": "qwen3.5:4b", "objective": "Audit code", "tools": ["python_syntax_check"], "next_agent": None},
        ],
    })
    assert "plan: T5 | mode: compact | lang: fr->en" in summary
    assert "1. agent-coder [qwen2.5-coder:14b] tools=[none] -> agent-auditor" in summary
    assert "2. agent-auditor [qwen3.5:4b] tools=[python_syntax_check] -> transcriber" in summary

    handoff = build_structured_handoff_file(
        step_num=1,
        total_steps=2,
        from_id="orchestrator",
        to_id="agent-coder",
        next_id="agent-auditor",
        task_en="Write SQL safe function",
        tools=[],
    )
    assert "step: 1/2 | orchestrator -> agent-coder | next: agent-auditor | tools: [none]" in handoff
    assert len(handoff) < 220

    wrapped = ensure_structured_agent_output("def ok(): return 1", from_id="agent-coder", to_id="agent-auditor", step_num=1, total_steps=2)
    assert wrapped.startswith("step: 1/2 | agent-coder -> agent-auditor | status: ok")
    # Pas de double en-tête imbriqué lors du relais suivant
    assert extract_structured_body(wrapped) == "def ok(): return 1"

    # Détection d'escalade d'outil à la demande par un agent aval
    assert parse_need_tool_request("need_tool: rag_search | query: MISRA-C rules") == ("rag_search", "MISRA-C rules")
    assert parse_need_tool_request("need_tool: python_syntax_check") == ("python_syntax_check", "")
    assert parse_need_tool_request("need_tool: unknown_xyz") is None


def test_procedural_routine_memory_hybrid_and_safety(client):
    """Vérifie la Mémoire des Routines (algorithme hybride rapide, sécurité destructive, action vs Q&A statique et isolation tenant)."""
    import asyncio
    from app.database import SessionLocal
    from app.services.routine_memory import (
        is_destructive_prompt,
        is_static_cache_eligible,
        lexical_similarity,
        lookup_learned_routine,
        normalize_prompt,
        record_learned_routine,
    )

    # 1. Sécurité & séparation action vs question statique
    assert is_destructive_prompt("rm -rf /tmp/prod") is True
    assert is_destructive_prompt("supprime toute la base de données") is True
    assert is_destructive_prompt("relance l'application Nexus") is False
    assert is_static_cache_eligible("relance l'application Nexus") is False
    assert is_static_cache_eligible("quelle est la météo aujourd'hui à Paris ?") is False
    assert is_static_cache_eligible("Quelle est la différence entre TCP et UDP ?") is True

    # 2. Similarité lexicale rapide sur paraphrases/fautes de frappe
    sim_close = lexical_similarity(normalize_prompt("relance l'application nexus"), normalize_prompt("relancer l'appli nexus"))
    assert sim_close >= 0.65

    # 3. Enregistrement SQLite + Fast-Replay exact + Hint/Replay sémantique + isolation tenant
    async def _exercise():
        with SessionLocal() as db:
            # Destructif jamais enregistré
            assert await record_learned_routine(
                db, tenant_id="tenant-alpha", prompt="rm -rf /var/data", kind="tool_routine", routed_to="agent-devops", use_embeddings=False
            ) is None

            # Enregistre une routine d'action multi-étapes avec vecteur simulé
            vec_restart = [0.6, 0.8, 0.0]
            rid = await record_learned_routine(
                db,
                tenant_id="tenant-alpha",
                prompt="Relance l'application Nexus sur le port 8000",
                kind="dynamic_plan",
                routed_to="chain",
                plan_steps=[{"agent_key": "agent-devops", "objective": "Restart app on 8000", "tools": []}],
                tools_used=["bash"],
                precomputed_embedding=vec_restart,
                use_embeddings=False,
            )
            assert rid is not None

            # Exact match -> fast_replay en < 50 ms
            m_exact = await lookup_learned_routine(
                db, tenant_id="tenant-alpha", prompt="relance l'application nexus sur le port 8000", use_embeddings=False
            )
            assert m_exact["match_tier"] == "fast_replay"
            assert m_exact["similarity"] == 1.0
            assert m_exact["routine"]["kind"] == "dynamic_plan"

            # Autre tenant -> miss (isolation stricte)
            m_other = await lookup_learned_routine(
                db, tenant_id="tenant-beta", prompt="relance l'application nexus sur le port 8000", use_embeddings=False
            )
            assert m_other["match_tier"] == "miss"

    asyncio.run(_exercise())

    # 4. Endpoint GET /api/routines accessible une fois authentifié
    login_r = client.post("/api/auth/login", json={"email": "operateur@alpha-elec.local", "password": "AlphaDemo2026!"})
    assert login_r.status_code == 200
    r_list = client.get("/api/routines")
    assert r_list.status_code == 200
    items = r_list.json()
    assert any("Relance l'application Nexus" in it["prompt_raw"] for it in items)














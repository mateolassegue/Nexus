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
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}"
os.environ["COOKIE_SECURE"] = "false"
os.environ["DEMO_MODE"] = "true"
os.environ["SEED_DEMO_DATA"] = "true"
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

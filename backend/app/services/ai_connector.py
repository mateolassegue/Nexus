"""Connecteur IA unifié compatible API OpenAI (/v1).

Supporte dynamiquement : llama.cpp, Ollama, MLX server, vLLM, LiteLLM et custom.
"""

from datetime import datetime, timezone
import time
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse
import httpx

from app.models import Connector
from app.security import decrypt_secret


CONNECTOR_PRESETS = [
    {
        "connector_type": "llamacpp",
        "label": "llama.cpp server",
        "default_url": "http://localhost:8081/v1",
        "default_model": "mistral-small-24b-instruct-q4",
        "description": "Serveur C++ léger idéal sur CPU/GPU embarqué ou poste ingénieur.",
    },
    {
        "connector_type": "ollama",
        "label": "Ollama",
        "default_url": "http://localhost:11434/v1",
        "default_model": "qwen2.5-coder:14b",
        "description": "Gestion simple des modèles GGUF locaux avec endpoint OpenAI /v1.",
    },
    {
        "connector_type": "mlx",
        "label": "MLX Server (Apple Silicon)",
        "default_url": "http://localhost:8080/v1",
        "default_model": "mlx-community/Qwen2.5-32B-Instruct-4bit",
        "description": "Inférence optimisée mémoire unifiée sur Mac Studio / Mac mini.",
    },
    {
        "connector_type": "vllm",
        "label": "vLLM",
        "default_url": "http://localhost:8000/v1",
        "default_model": "deepseek-r1-distill-32b",
        "description": "Moteur haut débit multi-utilisateurs sur GPU serveur dédié.",
    },
    {
        "connector_type": "litellm",
        "label": "LiteLLM Passerelle",
        "default_url": "http://litellm:4000/v1",
        "default_model": "tekhnica-fast-fr",
        "description": "Passerelle unifiée OpenAI /v1 pour IDE (VS Code, Continue, Cline) et fallbacks.",
    },
    {
        "connector_type": "openai_custom",
        "label": "API OpenAI-compatible",
        "default_url": "http://10.0.0.10:8000/v1",
        "default_model": "custom-model",
        "description": "Tout endpoint local ou privé respectant le protocole /v1/models et /v1/chat/completions.",
    },
]


def validate_connector_url(base_url: str) -> str:
    """Valide strictement le schéma (http/https uniquement) et nettoie l'URL."""
    cleaned = (base_url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("URL invalide : seul http:// ou https:// avec hôte valide est autorisé.")
    return cleaned


def _normalize_v1_url(base_url: str) -> str:
    cleaned = validate_connector_url(base_url)
    if not cleaned.endswith("/v1"):
        cleaned = f"{cleaned}/v1"
    return cleaned


async def test_connector(connector: Connector, timeout_sec: float = 5.0) -> Tuple[str, Optional[int], List[str], str]:
    """Teste la disponibilité d'un connecteur via `/v1/models` ou simulation propre."""
    now = datetime.now(timezone.utc)
    if connector.is_simulated:
        if connector.simulated_error:
            connector.status = "error"
            connector.last_latency_ms = 15020
            connector.last_error = connector.simulated_error
            connector.last_checked_at = now
            return "error", 15020, [], connector.simulated_error

        latency = 95 if connector.connector_type == "litellm" else 148
        models = connector.available_models or [connector.default_model]
        connector.status = "online"
        connector.last_latency_ms = latency
        connector.last_error = None
        connector.available_models = models
        connector.last_checked_at = now
        return "online", latency, models, f"Connecteur opérationnel (mode démo) — {len(models)} modèle(s) disponible(s)."

    url = f"{_normalize_v1_url(connector.base_url)}/models"
    headers = {}
    api_key = decrypt_secret(connector.api_key_encrypted)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout_sec, verify=False, trust_env=False) as client:
            resp = await client.get(url, headers=headers)
        latency_ms = int((time.perf_counter() - started) * 1000)

        if resp.status_code == 200:
            payload = resp.json()
            models = [m.get("id") for m in payload.get("data", []) if isinstance(m, dict) and m.get("id")]
            if not models:
                models = [connector.default_model]
            status = "degraded" if latency_ms > 2500 else "online"
            msg = (
                f"Connexion réussie ({latency_ms} ms) — {len(models)} modèle(s) détecté(s)."
                if status == "online"
                else f"Réponse lente ({latency_ms} ms) — vérifier la charge GPU."
            )
            connector.status = status
            connector.last_latency_ms = latency_ms
            connector.last_error = None if status == "online" else msg
            connector.available_models = models
            connector.last_checked_at = now
            return status, latency_ms, models, msg

        err_msg = f"HTTP {resp.status_code} retourné par {url}"
        connector.status = "error"
        connector.last_latency_ms = latency_ms
        connector.last_error = err_msg
        connector.last_checked_at = now
        return "error", latency_ms, [], err_msg

    except httpx.TimeoutException:
        err_msg = f"Timeout > {int(timeout_sec)}s sur {url}"
        connector.status = "error"
        connector.last_latency_ms = int(timeout_sec * 1000)
        connector.last_error = err_msg
        connector.last_checked_at = now
        return "error", int(timeout_sec * 1000), [], err_msg
    except httpx.ConnectError:
        err_msg = f"Connexion refusée sur {connector.base_url}"
        connector.status = "error"
        connector.last_latency_ms = None
        connector.last_error = err_msg
        connector.last_checked_at = now
        return "error", None, [], err_msg
    except Exception as exc:
        err_msg = f"Erreur réseau : {type(exc).__name__}"
        connector.status = "error"
        connector.last_latency_ms = None
        connector.last_error = err_msg
        connector.last_checked_at = now
        return "error", None, [], err_msg


async def chat_completion_optional(
    connector: Optional[Connector],
    system_prompt: str,
    user_message: str,
    timeout_sec: float = 25.0,
    model_override: Optional[str] = None,
) -> Optional[str]:
    """Tente un appel réel OpenAI `/v1/chat/completions` si le connecteur n'est pas simulé."""
    if not connector or connector.is_simulated or connector.status == "error":
        return None

    url = f"{_normalize_v1_url(connector.base_url)}/chat/completions"
    headers = {"Content-Type": "application/json"}
    api_key = decrypt_secret(connector.api_key_encrypted)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    body: Dict[str, Any] = {
        "model": model_override or connector.default_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ],
        "temperature": 0.25,
        "max_tokens": 450,
    }
    if connector.connector_type == "ollama":
        body["reasoning_effort"] = "none"
    try:
        async with httpx.AsyncClient(timeout=timeout_sec, verify=False, trust_env=False) as client:
            resp = await client.post(url, headers=headers, json=body)
        if resp.status_code != 200:
            return None
        data = resp.json()
        msg = data.get("choices", [{}])[0].get("message", {}) or {}
        content = (msg.get("content") or "").strip()
        if not content and msg.get("reasoning"):
            content = str(msg.get("reasoning")).strip()
        return content or None
    except Exception:
        return None


async def test_embedding_endpoint(
    endpoint_url: str,
    model_name: str = "BAAI/bge-m3",
    sample_text: str = "Test BGE-M3",
    default_dim: int = 1024,
    demo_mode: bool = True,
) -> Dict[str, Any]:
    """Teste l'endpoint `/v1/embeddings` (BGE-M3) sans journaliser le texte."""
    url = f"{_normalize_v1_url(endpoint_url)}/embeddings"
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=45.0, verify=False, trust_env=False) as client:
            resp = await client.post(url, json={"model": model_name, "input": sample_text})
        latency_ms = int((time.perf_counter() - started) * 1000)
        if resp.status_code == 200:
            data = resp.json().get("data", [])
            vec = data[0].get("embedding", []) if data else []
            return {
                "ok": True,
                "mode": "live",
                "model": model_name,
                "dimension": len(vec) or default_dim,
                "latency_ms": latency_ms,
                "message": f"Embedding {model_name} généré en {latency_ms} ms ({len(vec) or default_dim} dim).",
            }
    except Exception:
        pass

    if demo_mode:
        return {
            "ok": True,
            "mode": "demo_stub",
            "model": model_name,
            "dimension": default_dim,
            "latency_ms": 42,
            "message": f"Stub BGE-M3 actif ({default_dim} dim) — endpoint {url} non démarré hors Docker.",
        }

    return {
        "ok": False,
        "mode": "live",
        "model": model_name,
        "dimension": default_dim,
        "latency_ms": None,
        "message": f"Endpoint embeddings inaccessible : {url}",
    }

"""Indexation et recherche vectorielle RAG locale (isolée par entreprise).

Permet un vrai RAG fonctionnel immédiatement sur ce PC via Ollama (`/v1/embeddings`)
sans nécessiter Docker/Qdrant. En production Docker, Qdrant prend le relais.
"""

from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import httpx

from app.config import get_settings
from app.models import Tenant
from app.services.vault_service import get_tenant_vault_dir

settings = get_settings()

INDEX_DIR = Path("./data/rag_index")
SUPPORTED_EXTS = {".md", ".txt", ".csv", ".json", ".log"}


def _safe_tenant_folder(tenant: Tenant) -> Optional[Path]:
    """Résout le dossier réel local correspondant au tenant (anti path traversal)."""
    raw = (tenant.nas_mount_path or "").strip()
    if ".." in raw or "\x00" in raw or "\\" in raw:
        return None
    p = Path(raw)
    if p.exists() and p.is_dir():
        return p
    # Fallback propre : /mnt/nas/<slug-folder> -> <NAS_ROOT_PATH>/<slug-folder>
    if raw.startswith("/mnt/nas/"):
        sub = raw[len("/mnt/nas/"):].strip("/")
        candidate = Path(settings.nas_root_path) / sub
        if candidate.exists() and candidate.is_dir():
            return candidate
    # Fallback par slug
    by_slug = Path(settings.nas_root_path) / tenant.slug
    if by_slug.exists() and by_slug.is_dir():
        return by_slug
    return None


def _index_file_path(collection_name: str) -> Path:
    INDEX_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in collection_name if c.isalnum() or c in ("-", "_"))
    return INDEX_DIR / f"{safe}.json"


def _chunk_text(text: str, chunk_size: int = 700, overlap: int = 120) -> List[str]:
    clean = text.strip()
    if not clean:
        return []
    if len(clean) <= chunk_size:
        return [clean]
    chunks: List[str] = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + chunk_size)
        chunks.append(clean[start:end].strip())
        if end >= len(clean):
            break
        start = max(0, end - overlap)
    return chunks


def _cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _normalize_v1(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    if not cleaned.endswith("/v1"):
        cleaned = f"{cleaned}/v1"
    return cleaned


async def embed_texts(
    texts: List[str],
    endpoint_url: Optional[str] = None,
    model: Optional[str] = None,
    timeout_sec: float = 60.0,
) -> Tuple[List[List[float]], str, str]:
    """Calcule de vrais vecteurs d'embeddings via API OpenAI `/v1/embeddings`."""
    ep = _normalize_v1(endpoint_url or settings.embedding_endpoint)
    if "11434" not in ep and "litellm" in ep:
        ep = "http://127.0.0.1:11434/v1"
    ep = ep.replace("://localhost:", "://127.0.0.1:")
    mdl = model or settings.embedding_model
    url = f"{ep}/embeddings"

    candidates = [mdl]
    if "/" in mdl:
        candidates.append(mdl.split("/")[-1])
    for fb in (settings.embedding_model, "bge-m3", "nomic-embed-text:latest"):
        if fb and fb not in candidates:
            candidates.append(fb)

    resp = None
    async with httpx.AsyncClient(timeout=timeout_sec, verify=False, trust_env=False) as client:
        for cand in candidates:
            resp = await client.post(url, json={"model": cand, "input": texts})
            if resp.status_code == 200:
                mdl = cand
                break
            if resp.status_code != 404:
                break
    if resp is None or resp.status_code != 200:
        code = resp.status_code if resp is not None else 0
        raise RuntimeError(f"HTTP {code} depuis {url}")
    payload = resp.json()
    items = sorted(payload.get("data", []), key=lambda x: x.get("index", 0))
    vectors = [it.get("embedding", []) for it in items]
    if len(vectors) != len(texts) or not vectors or not vectors[0]:
        raise RuntimeError("Réponse embeddings vide ou incomplète.")
    return vectors, mdl, "live"


async def index_tenant_documents(tenant: Tenant) -> Dict[str, Any]:
    """Lit les documents locaux du NAS de l'entreprise, les découpe et les indexe avec de vrais embeddings."""
    folder = _safe_tenant_folder(tenant)

    roots: List[Tuple[str, Path]] = []
    if folder:
        roots.append(("nas", folder))
    vault_dir = get_tenant_vault_dir(tenant.slug)
    if vault_dir.exists() and vault_dir.is_dir():
        roots.append(("vault", vault_dir))

    files: List[Tuple[str, Path, Path]] = []
    for prefix, root in roots:
        for f in sorted(root.rglob("*")):
            if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS:
                files.append((prefix, root, f))
    if not files:
        raise RuntimeError(f"Aucun fichier indexable ({', '.join(sorted(SUPPORTED_EXTS))}) dans le NAS ou le coffre Obsidian.")

    chunk_records: List[Dict[str, Any]] = []
    for prefix, root, f in files:
        rel_name = f"{prefix}/{f.relative_to(root).as_posix()}"
        text = f.read_text(encoding="utf-8", errors="ignore")
        for idx, chunk in enumerate(_chunk_text(text)):
            chunk_records.append({
                "source": rel_name,
                "chunk_index": idx,
                "text": chunk,
            })

    vectors, model_used, mode = await embed_texts(
        [c["text"] for c in chunk_records],
        endpoint_url=settings.embedding_endpoint,
        model=tenant.embedding_model or settings.embedding_model,
    )

    dim = len(vectors[0])
    for rec, vec in zip(chunk_records, vectors):
        rec["embedding"] = vec

    idx_path = _index_file_path(tenant.qdrant_collection)
    store = {
        "tenant_id": tenant.id,
        "collection": tenant.qdrant_collection,
        "model": model_used,
        "dimension": dim,
        "mode": mode,
        "indexed_at": datetime.now(timezone.utc).isoformat(),
        "files_count": len(files),
        "chunks_count": len(chunk_records),
        "chunks": chunk_records,
    }
    idx_path.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")

    tenant.indexed_documents = len(files)
    tenant.nas_status = "connected"
    tenant.nas_last_check = datetime.now(timezone.utc)

    return {
        "ok": True,
        "mode": "local_vector_store",
        "collection": tenant.qdrant_collection,
        "model": model_used,
        "dimension": dim,
        "files_indexed": len(files),
        "chunks_indexed": len(chunk_records),
        "sources": [f"{prefix}/{f.relative_to(root).as_posix()}" for prefix, root, f in files],
        "indexed_at": store["indexed_at"],
    }


def get_local_index_stats(tenant: Tenant) -> Optional[Dict[str, Any]]:
    idx_path = _index_file_path(tenant.qdrant_collection)
    if not idx_path.exists():
        return None
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
        return {
            "collection": data.get("collection"),
            "model": data.get("model"),
            "dimension": data.get("dimension"),
            "files_count": data.get("files_count", 0),
            "chunks_count": data.get("chunks_count", 0),
            "indexed_at": data.get("indexed_at"),
        }
    except Exception:
        return None


async def search_tenant_documents(
    tenant: Tenant,
    query: str,
    top_k: int = 4,
) -> Dict[str, Any]:
    """Recherche sémantique réelle (cosine similarity) dans l'index isolé du tenant."""
    idx_path = _index_file_path(tenant.qdrant_collection)
    if not idx_path.exists():
        await index_tenant_documents(tenant)

    store = json.loads(idx_path.read_text(encoding="utf-8"))
    chunks = store.get("chunks", [])
    if not chunks:
        return {"collection": tenant.qdrant_collection, "model": store.get("model"), "hits": []}

    q_vecs, model_used, _ = await embed_texts(
        [query],
        endpoint_url=settings.embedding_endpoint,
        model=store.get("model") or tenant.embedding_model or settings.embedding_model,
    )
    q_vec = q_vecs[0]

    import re as _re
    q_tokens = {t for t in _re.findall(r"[a-zàâäéèêëïîôöùûüç0-9_-]{3,}", query.lower()) if t not in {"les", "des", "une", "pour", "dans", "nos", "est", "sont", "quel", "quelle", "quels", "quelles", "avec", "sur", "par", "que", "qui", "notre", "votre"}}
    scored = []
    for c in chunks:
        cos = _cosine_similarity(q_vec, c.get("embedding", []))
        c_low = (c.get("source", "") + " " + c.get("text", "")).lower()
        kw_hits = sum(1 for t in q_tokens if t in c_low)
        kw_bonus = min(0.28, (kw_hits / max(1, len(q_tokens))) * 0.35) if q_tokens else 0.0
        hybrid = min(1.0, cos + kw_bonus)
        scored.append({
            "source": c["source"],
            "chunk_index": c["chunk_index"],
            "score": round(hybrid, 4),
            "text": c["text"],
        })
    scored.sort(key=lambda x: x["score"], reverse=True)

    return {
        "collection": tenant.qdrant_collection,
        "model": model_used,
        "dimension": store.get("dimension"),
        "hits": scored[: max(1, min(top_k, 10))],
    }

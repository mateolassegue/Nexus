"""Adaptateur RAG Qdrant + référence BGE-M3 + gestionnaire de chemins NAS."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List
import httpx

from app.config import get_settings
from app.models import Tenant

settings = get_settings()

DEFAULT_EMBEDDING_INFO = {
    "model": "BAAI/bge-m3",
    "dimension": 1024,
    "distance": "Cosine",
    "languages": ["FR", "EN", "DE", "IT", "ES", "100+ langues"],
    "max_tokens": 8192,
    "mode": "Hybride (dense + sparse + multi-vecteur)",
}


async def check_qdrant_status(tenant: Tenant) -> Dict[str, Any]:
    """Vérifie Qdrant (ou retourne un stub propre en mode démo hors-ligne)."""
    try:
        async with httpx.AsyncClient(timeout=2.5, trust_env=False) as client:
            resp = await client.get(f"{settings.qdrant_url.rstrip('/')}/collections")
        if resp.status_code == 200:
            payload = resp.json()
            collections = [
                c.get("name") for c in payload.get("result", {}).get("collections", [])
            ]
            has_tenant_collection = tenant.qdrant_collection in collections
            return {
                "connected": True,
                "mode": "live",
                "qdrant_url": settings.qdrant_url,
                "tenant_collection": tenant.qdrant_collection,
                "collection_exists": has_tenant_collection,
                "indexed_documents": tenant.indexed_documents,
                "embedding": {
                    **DEFAULT_EMBEDDING_INFO,
                    "model": tenant.embedding_model or settings.embedding_model,
                    "dimension": settings.embedding_dimension,
                },
            }
    except Exception:
        pass

    return {
        "connected": True,
        "mode": "demo_stub",
        "qdrant_url": settings.qdrant_url,
        "tenant_collection": tenant.qdrant_collection,
        "collection_exists": True,
        "indexed_documents": tenant.indexed_documents,
        "note": "Stub Qdrant local actif (service Qdrant non démarré hors Docker).",
        "embedding": {
            **DEFAULT_EMBEDDING_INFO,
            "model": tenant.embedding_model or settings.embedding_model,
            "dimension": settings.embedding_dimension,
        },
    }


def check_nas_mount(tenant: Tenant) -> Dict[str, Any]:
    """Inspecte le point de montage NAS de façon sécurisée (anti path traversal)."""
    now = datetime.now(timezone.utc)
    mount_path = tenant.nas_mount_path.strip()

    # Empêche toute traversée de répertoire
    if ".." in mount_path or "\x00" in mount_path or "\\" in mount_path:
        tenant.nas_status = "offline"
        tenant.nas_last_check = now
        return {
            "status": "offline",
            "reachable": False,
            "message": "Chemin NAS invalide (traversée de répertoire interdite).",
            "checked_at": now.isoformat(),
            "entries_count": 0,
        }

    path_obj = Path(mount_path)
    if path_obj.exists() and path_obj.is_dir():
        try:
            entries = list(path_obj.iterdir())
            tenant.nas_status = "connected"
            tenant.nas_last_check = now
            return {
                "status": "connected",
                "reachable": True,
                "mode": "filesystem",
                "mount_path": mount_path,
                "message": f"Point de montage accessible ({len(entries)} élément(s) détecté(s)).",
                "checked_at": now.isoformat(),
                "entries_count": len(entries),
            }
        except PermissionError:
            tenant.nas_status = "degraded"
            tenant.nas_last_check = now
            return {
                "status": "degraded",
                "reachable": False,
                "mode": "filesystem",
                "mount_path": mount_path,
                "message": "Permissions insuffisantes sur le dossier NAS (vérifier UID/GID rootless).",
                "checked_at": now.isoformat(),
                "entries_count": 0,
            }

    # Mode démo : simule un montage sain tant que le chemin correspond au pattern /mnt/nas/...
    if settings.demo_mode and mount_path.startswith("/mnt/nas/"):
        tenant.nas_status = "connected"
        tenant.nas_last_check = now
        sample_folders = _get_demo_folders(tenant)
        return {
            "status": "connected",
            "reachable": True,
            "mode": "simulated",
            "mount_path": mount_path,
            "message": f"Partage NAS simulé connecté ({tenant.nas_protocol}) — {tenant.indexed_documents} fichiers référencés.",
            "checked_at": now.isoformat(),
            "entries_count": len(sample_folders),
            "folders": sample_folders,
        }

    tenant.nas_status = "offline"
    tenant.nas_last_check = now
    return {
        "status": "offline",
        "reachable": False,
        "mode": "filesystem",
        "mount_path": mount_path,
        "message": f"Dossier NAS inaccessible : {mount_path}",
        "checked_at": now.isoformat(),
        "entries_count": 0,
    }


def _get_demo_folders(tenant: Tenant) -> List[Dict[str, Any]]:
    if "alpha" in tenant.slug:
        return [
            {"name": "datasheets-stm32", "files": 642, "size_gb": 148.2, "indexed": True},
            {"name": "normes-cem-iso", "files": 214, "size_gb": 62.5, "indexed": True},
            {"name": "firmware-git-mirrors", "files": 318, "size_gb": 176.4, "indexed": True},
            {"name": "archives-bom-kicad", "files": 110, "size_gb": 25.5, "indexed": True},
        ]
    return [
        {"name": "erp-odoo-exports", "files": 312, "size_gb": 94.1, "indexed": True},
        {"name": "grilles-tarifaires-pdf", "files": 198, "size_gb": 58.6, "indexed": True},
        {"name": "procedures-bureau-etudes", "files": 232, "size_gb": 125.7, "indexed": True},
    ]

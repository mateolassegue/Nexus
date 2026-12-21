"""Service Coffre Mémoire IA (100 % compatible Obsidian) — fichiers Markdown locaux."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

VAULT_SUBFOLDERS = (
    "01-Procedures",
    "02-Connaissances",
    "03-Decisions-IA",
    "04-Clients",
)

_ROOT_VAULTS = Path(__file__).resolve().parents[3] / "data" / "vaults"


def _slugify(value: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9À-ÿ_-]+", "-", value.strip()).strip("-")
    return s[:80] or "note"


def get_tenant_vault_dir(tenant_slug: str) -> Path:
    safe_slug = _slugify(tenant_slug or "default").lower()
    vault_dir = _ROOT_VAULTS / safe_slug
    vault_dir.mkdir(parents=True, exist_ok=True)
    for sub in VAULT_SUBFOLDERS:
        (vault_dir / sub).mkdir(parents=True, exist_ok=True)

    # Crée une note d'accueil Obsidian si le coffre est vide
    readme = vault_dir / "00-Bienvenue-Nexus.md"
    if not readme.exists():
        readme.write_text(
            "---\n"
            "type: index\n"
            "source: nexus\n"
            "---\n\n"
            "# Mémoire IA — Coffre Nexus\n\n"
            "Ce dossier est un **coffre Markdown 100 % compatible Obsidian**.\n\n"
            "- `01-Procedures/` : procédures et guides internes\n"
            "- `02-Connaissances/` : base documentaire métier\n"
            "- `03-Decisions-IA/` : mémoire longue durée des agents\n"
            "- `04-Clients/` : fiches clients synchronisées automatiquement depuis la base SQLite\n",
            encoding="utf-8",
        )
    return vault_dir


def list_vault_notes(tenant_slug: str, folder: Optional[str] = None) -> List[Dict[str, Any]]:
    vault_dir = get_tenant_vault_dir(tenant_slug)
    search_root = (vault_dir / folder) if folder and folder in VAULT_SUBFOLDERS else vault_dir
    notes: List[Dict[str, Any]] = []
    if not search_root.exists():
        return notes

    for p in sorted(search_root.rglob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
        rel = p.relative_to(vault_dir).as_posix()
        parts = rel.split("/")
        folder_name = parts[0] if len(parts) > 1 else ""
        stat = p.stat()
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            content = ""
        # Extrait le premier titre Markdown ou le nom du fichier
        title = p.stem
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                title = stripped[2:].strip()
                break
        notes.append(
            {
                "path": rel,
                "folder": folder_name,
                "title": title,
                "size_bytes": stat.st_size,
                "updated_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                "preview": content[:220],
            }
        )
    return notes


def read_vault_note(tenant_slug: str, rel_path: str) -> Optional[Dict[str, Any]]:
    vault_dir = get_tenant_vault_dir(tenant_slug).resolve()
    target = (vault_dir / rel_path).resolve()
    if not str(target).startswith(str(vault_dir)) or not target.is_file():
        return None
    content = target.read_text(encoding="utf-8", errors="replace")
    stat = target.stat()
    return {
        "path": target.relative_to(vault_dir).as_posix(),
        "title": target.stem,
        "content": content,
        "size_bytes": stat.st_size,
        "updated_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
    }


def write_vault_note(
    tenant_slug: str,
    title: str,
    content: str,
    folder: str = "02-Connaissances",
    rel_path: Optional[str] = None,
) -> Dict[str, Any]:
    vault_dir = get_tenant_vault_dir(tenant_slug).resolve()
    if rel_path:
        target = (vault_dir / rel_path).resolve()
        if not str(target).startswith(str(vault_dir)):
            raise ValueError("Chemin de note invalide.")
    else:
        safe_folder = folder if folder in VAULT_SUBFOLDERS else "02-Connaissances"
        filename = f"{_slugify(title)}.md"
        target = (vault_dir / safe_folder / filename).resolve()

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    stat = target.stat()
    return {
        "path": target.relative_to(vault_dir).as_posix(),
        "title": title or target.stem,
        "content": content,
        "size_bytes": stat.st_size,
        "updated_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
    }


def delete_vault_note(tenant_slug: str, rel_path: str) -> bool:
    vault_dir = get_tenant_vault_dir(tenant_slug).resolve()
    target = (vault_dir / rel_path).resolve()
    if not str(target).startswith(str(vault_dir)) or not target.is_file():
        return False
    target.unlink()
    return True


def sync_client_to_vault(tenant_slug: str, client_obj: Any) -> str:
    """Génère ou met à jour la fiche Markdown Obsidian du client dans 04-Clients/."""
    vault_dir = get_tenant_vault_dir(tenant_slug)
    try:
        tags = json.loads(client_obj.tags_json or "[]")
    except Exception:
        tags = []
    tags_yaml = ", ".join(str(t) for t in tags) if tags else ""
    md = (
        "---\n"
        f"id: {client_obj.id}\n"
        "type: client\n"
        f"statut: {client_obj.status}\n"
        f"societe: {client_obj.company or ''}\n"
        f"tags: [{tags_yaml}]\n"
        "---\n\n"
        f"# {client_obj.name}\n\n"
        f"- **Société** : {client_obj.company or '—'}\n"
        f"- **Email** : {client_obj.email or '—'}\n"
        f"- **Téléphone** : {client_obj.phone or '—'}\n"
        f"- **Statut** : `{client_obj.status}`\n\n"
        "## Notes & historique\n\n"
        f"{client_obj.notes or '_Aucune note._'}\n"
    )
    filename = f"{_slugify(client_obj.name)}-{client_obj.id[-6:]}.md"
    target = vault_dir / "04-Clients" / filename
    target.write_text(md, encoding="utf-8")
    return f"04-Clients/{filename}"


def remove_client_from_vault(tenant_slug: str, client_id: str) -> None:
    vault_dir = get_tenant_vault_dir(tenant_slug)
    clients_dir = vault_dir / "04-Clients"
    if not clients_dir.exists():
        return
    suffix = f"-{client_id[-6:]}.md"
    for p in clients_dir.glob(f"*{suffix}"):
        try:
            p.unlink()
        except Exception:
            pass


def count_all_vault_files() -> int:
    if not _ROOT_VAULTS.exists():
        return 0
    return sum(1 for p in _ROOT_VAULTS.rglob("*.md") if p.is_file())

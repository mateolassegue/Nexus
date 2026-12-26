"""Mémoire utilisateur persistante multi-conversations pour Nexus (par tenant).

Stocke automatiquement les faits clés déclarés par l'utilisateur (nom/prénom, ville, rôle,
préférences et notes explicitement mémorisées) dans `backend/data/memories/{tenant_id}.json`
et les réinjecte dans le contexte des agents et du Boss — y compris entre deux chats Open WebUI.
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

_MEMORIES_DIR = Path(__file__).resolve().parents[2] / "data" / "memories"

_NAME_PATTERNS = [
    re.compile(r"\bje\s+m['’]appelle\s+([A-ZÀ-ÖØ-Ýa-zà-öø-ÿ][A-ZÀ-ÖØ-Ýa-zà-öø-ÿ\-]{1,28}(?:\s+[A-ZÀ-ÖØ-Ýa-zà-öø-ÿ\-]{2,28})?)", re.IGNORECASE),
    re.compile(r"\bmon\s+(?:pr[ée]nom|nom)\s+(?:est|c['’]est)\s+([A-ZÀ-ÖØ-Ýa-zà-öø-ÿ][A-ZÀ-ÖØ-Ýa-zà-öø-ÿ\-]{1,28}(?:\s+[A-ZÀ-ÖØ-Ýa-zà-öø-ÿ\-]{2,28})?)", re.IGNORECASE),
    re.compile(r"\bappelle[- ]moi\s+([A-ZÀ-ÖØ-Ýa-zà-öø-ÿ][A-ZÀ-ÖØ-Ýa-zà-öø-ÿ\-]{1,28})", re.IGNORECASE),
]

_CITY_PATTERNS = [
    re.compile(r"\bj['’]habite\s+(?:[àa]|en|au)\s+([A-ZÀ-ÖØ-Ýa-zà-öø-ÿ][A-ZÀ-ÖØ-Ýa-zà-öø-ÿ\-'’ ]{1,32})", re.IGNORECASE),
    re.compile(r"\bje\s+(?:vis|suis\s+bas[ée]e?)\s+(?:[àa]|en|au)\s+([A-ZÀ-ÖØ-Ýa-zà-öø-ÿ][A-ZÀ-ÖØ-Ýa-zà-öø-ÿ\-'’ ]{1,32})", re.IGNORECASE),
    re.compile(r"\bma\s+ville\s+(?:est|c['’]est)\s+([A-ZÀ-ÖØ-Ýa-zà-öø-ÿ][A-ZÀ-ÖØ-Ýa-zà-öø-ÿ\-'’ ]{1,32})", re.IGNORECASE),
]

_ROLE_PATTERNS = [
    re.compile(r"\bje\s+travaille\s+(?:chez|pour|comme|en\s+tant\s+que)\s+([^\n.!?]{2,60})", re.IGNORECASE),
    re.compile(r"\bje\s+suis\s+(?:d[ée]veloppeur|ing[ée]nieur|fondateur|directeur|chef\s+de\s+projet|architecte|[ée]tudiant|freelance|consultant|technicien)([^\n.!?]{0,50})", re.IGNORECASE),
]

_REMEMBER_RE = re.compile(
    r"\b(?:retiens|souviens[- ]toi|m[ée]morise|enregistre\s+en\s+m[ée]moire|note\s+en\s+m[ée]moire)\s*(?:que|:)?\s+([^\n]{3,200})",
    re.IGNORECASE,
)

_FORGET_ALL_RE = re.compile(
    r"\b(?:efface|vide|supprime|r[ée]initialise)\s+(?:toute\s+)?(?:ma|la)\s+m[ée]moire\b",
    re.IGNORECASE,
)

_STOP_WORDS_TAIL = {"et", "mais", "ou", "donc", "car", "pour", "avec", "sans", "dans", "sur", "qui", "que", "quoi", "tu", "je"}


def _clean_entity(raw: str, capitalize_proper: bool = False) -> str:
    txt = re.split(r"[,.;:!?\n]", (raw or "").strip())[0].strip()
    words = txt.split()
    while words and words[-1].lower() in _STOP_WORDS_TAIL:
        words.pop()
    res = " ".join(words).strip()
    if capitalize_proper and res and res == res.lower():
        res = "-".join(p.capitalize() for p in res.split("-"))
        res = " ".join(p[0].upper() + p[1:] if p else p for p in res.split())
    return res


def _memory_path(tenant_id: str, base_dir: Optional[Path] = None) -> Path:
    safe_tid = re.sub(r"[^a-zA-Z0-9_\-]", "_", (tenant_id or "default").strip()) or "default"
    root = base_dir or _MEMORIES_DIR
    return root / f"{safe_tid}.json"


def load_memory(tenant_id: str, base_dir: Optional[Path] = None) -> Dict[str, Any]:
    path = _memory_path(tenant_id, base_dir=base_dir)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("profile", {})
                data.setdefault("notes", [])
                return data
        except Exception:
            pass
    return {"profile": {}, "notes": [], "updated_at": None}


def save_memory(tenant_id: str, data: Dict[str, Any], base_dir: Optional[Path] = None) -> None:
    path = _memory_path(tenant_id, base_dir=base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def extract_and_update_memory(
    tenant_id: str,
    user_text: str,
    base_dir: Optional[Path] = None,
) -> List[str]:
    """Extrait automatiquement les faits clés (< 1 ms) et met à jour la mémoire persistante."""
    text = (user_text or "").strip()
    if not text or len(text) > 1500:
        return []

    if _FORGET_ALL_RE.search(text):
        save_memory(tenant_id, {"profile": {}, "notes": []}, base_dir=base_dir)
        return ["mémoire réinitialisée"]

    mem = load_memory(tenant_id, base_dir=base_dir)
    profile: Dict[str, str] = dict(mem.get("profile") or {})
    notes: List[str] = list(mem.get("notes") or [])
    updates: List[str] = []

    # 1. Prénom / Nom
    for pat in _NAME_PATTERNS:
        m = pat.search(text)
        if m:
            cand = _clean_entity(m.group(1), capitalize_proper=True)
            if cand and len(cand) >= 2 and cand.lower() not in {"comment", "qui", "quoi", "pas", "plus"}:
                if profile.get("name") != cand:
                    profile["name"] = cand
                    updates.append(f"nom = {cand}")
                break

    # 2. Ville / Localisation
    for pat in _CITY_PATTERNS:
        m = pat.search(text)
        if m:
            cand = _clean_entity(m.group(1), capitalize_proper=True)
            if cand and len(cand) >= 2 and cand.lower() not in {"ici", "là", "maison", "bureau"}:
                if profile.get("city") != cand:
                    profile["city"] = cand
                    updates.append(f"ville = {cand}")
                break

    # 3. Poste / Entreprise
    for pat in _ROLE_PATTERNS:
        m = pat.search(text)
        if m:
            cand = _clean_entity(m.group(0))
            if cand and len(cand) >= 6 and profile.get("role") != cand:
                profile["role"] = cand
                updates.append(f"profil = {cand}")
            break

    # 4. Commande explicite "retiens que ..." / "souviens-toi que ..."
    m_rem = _REMEMBER_RE.search(text)
    if m_rem:
        fact = m_rem.group(1).strip().rstrip(".")
        if fact and fact not in notes:
            notes.append(fact)
            notes = notes[-30:]
            updates.append(f"note = {fact[:60]}")

    if updates:
        mem["profile"] = profile
        mem["notes"] = notes
        save_memory(tenant_id, mem, base_dir=base_dir)

    return updates


def sync_memory_from_messages(
    tenant_id: str,
    messages: List[Dict[str, str]],
    base_dir: Optional[Path] = None,
) -> List[str]:
    """Parcourt les messages utilisateur de la conversation pour persister tout fait non encore enregistré."""
    all_updates: List[str] = []
    for m in messages:
        if m.get("role") == "user" and (m.get("content") or "").strip():
            upd = extract_and_update_memory(tenant_id, m["content"], base_dir=base_dir)
            if upd:
                all_updates.extend(upd)
    return all_updates


def get_remembered_city(tenant_id: str, base_dir: Optional[Path] = None) -> str:
    mem = load_memory(tenant_id, base_dir=base_dir)
    return str((mem.get("profile") or {}).get("city") or "").strip()


def format_memory_prompt_block(
    tenant_id: str,
    base_dir: Optional[Path] = None,
) -> Tuple[str, int]:
    """Retourne `(bloc_texte_systeme, nb_faits)` avec date/heure réelle + mémoire persistante."""
    mem = load_memory(tenant_id, base_dir=base_dir)
    profile: Dict[str, str] = mem.get("profile") or {}
    notes: List[str] = mem.get("notes") or []

    now_str = datetime.now().strftime("%d/%m/%Y à %H:%M")
    lines = [f"Date et heure actuelles du système : {now_str}."]
    fact_count = 0

    if profile.get("name"):
        lines.append(f"- Nom/prénom de l'utilisateur : {profile['name']}")
        fact_count += 1
    if profile.get("city"):
        lines.append(f"- Ville / localisation habituelle : {profile['city']}")
        fact_count += 1
    if profile.get("role"):
        lines.append(f"- Profil professionnel : {profile['role']}")
        fact_count += 1
    for n in notes[-12:]:
        lines.append(f"- Fait mémorisé : {n}")
        fact_count += 1

    if fact_count > 0:
        header = (
            "\n\nMémoire persistante de l'utilisateur (informations fiables issues de ses conversations précédentes — "
            "utilise-les directement quand il pose une question personnelle comme son nom ou sa ville) :\n"
        )
        return header + "\n".join(lines), fact_count

    return f"\n\nContexte temporel : {lines[0]}", 0

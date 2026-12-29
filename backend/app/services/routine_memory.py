"""Mémoire procédurale des routines apprises (algorithme hybride rapide : lexical + embeddings bge-m3).

Fonctionnement en 3 paliers à chaque prompt entrant (avant d'appeler le LLM Orchestrateur) :
1. **Score ≥ 0,92 (`fast_replay`)** :
   - Routine d'action / plan autonome (`dynamic_plan`, `specialist`) : rejoue immédiatement la
     recette validée (0 appel LLM de planification/routage, ~15-25 ms) en ré-exécutant réellement
     l'action ou les agents adaptés au matériel.
   - Question statique pure (`static_qa`, score ≥ 0,94, sans outil/action/temps réel) : renvoie la
     réponse validée en ~20 ms sans réveiller le modèle lourd.
2. **Score 0,75 – 0,92 (`hint`)** :
   - Transmet un indice ultra-compact à l'Orchestrateur (*« Routine proche déjà réussie : ... »*)
     pour qu'il adapte plus vite et plus fiablement les paramètres.
3. **Score < 0,75 (`miss`)** :
   - Routage normal + auto-apprentissage automatique dès que l'exécution se termine avec succès.

Sécurité : aucune commande destructive (`rm`, `delete`, `drop`, `force push`...) n'est jamais
rejouée automatiquement sans passage par l'Orchestrateur.
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple
import uuid

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import LearnedRoutine

FAST_REPLAY_THRESHOLD = 0.85
STATIC_CACHE_THRESHOLD = 0.94
HINT_THRESHOLD = 0.72
MAX_ROUTINES_PER_TENANT = 300

_STOPWORDS = {
    "le", "la", "les", "de", "du", "des", "un", "une", "et", "ou", "a", "au", "aux",
    "en", "dans", "sur", "pour", "par", "avec", "sans", "ce", "cet", "cette", "ces",
    "mon", "ma", "mes", "ton", "ta", "tes", "son", "sa", "ses", "moi", "toi", "je",
    "tu", "il", "elle", "on", "nous", "vous", "ils", "st", "stp", "svp", "merci",
    "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "with", "me", "my",
    "please", "can", "you", "est", "sont", "que", "qui", "quoi", "faire", "fait",
}

_DESTRUCTIVE_RE = re.compile(
    r"\b(?:rm\s+-|rm\b|rmdir\b|delete\b|supprim\w*|effac\w*|drop\s+table\b|truncate\b|reset\s+--hard|force\s+push|format\b|kill\s+-9|purge\w*|r[eé]voqu\w*)",
    re.IGNORECASE,
)

_DYNAMIC_OR_VOLATILE_RE = re.compile(
    r"\b(m[eé]t[eé]o|weather|heure|time|date|aujourd'hui|today|maintenant|now|demain|actualit|news|"
    r"stock|inventory|prix\s+actuel|statut|status|relance|red[eé]marre|restart|lance|run|ex[eé]cute|"
    r"cr[eé]e|create|modifie|edit|corrige|fix|ajoute|add|push|commit|git|docker|test|pytest|lis|read|"
    r"fichier|file|\.py|\.ts|\.js|\.json|\.md|/|facture|commande|devis)\b",
    re.IGNORECASE,
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def normalize_prompt(text: str) -> str:
    """Normalise un prompt (minuscules, sans accents ni ponctuation superflue)."""
    raw = unicodedata.normalize("NFKD", (text or "").strip().lower())
    no_acc = "".join(ch for ch in raw if not unicodedata.combining(ch))
    return _NON_ALNUM_RE.sub(" ", no_acc).strip()


def is_destructive_prompt(text: str) -> bool:
    return bool(_DESTRUCTIVE_RE.search(text or ""))


def is_static_cache_eligible(text: str, *, has_tools: bool = False) -> bool:
    """Retourne True uniquement pour une question de connaissance stable (jamais une action ni un outil)."""
    if has_tools:
        return False
    s = (text or "").strip()
    if len(s) < 12 or len(s) > 400:
        return False
    if is_destructive_prompt(s):
        return False
    if _DYNAMIC_OR_VOLATILE_RE.search(s):
        return False
    return True


_SYNONYM_MAP = {
    "redem": "relan",
    "resta": "relan",
    "reboo": "relan",
    "relan": "relan",
    "serve": "appli",
    "appli": "appli",
    "servi": "appli",
    "lance": "run",
    "execu": "run",
    "demarr": "run",
    "start": "run",
    "verif": "audit",
    "contr": "audit",
    "audit": "audit",
    "secur": "secur",
    "ecris": "code",
    "ecrir": "code",
    "write": "code",
    "cree": "code",
    "creer": "code",
}


def _token_set(norm: str) -> set[str]:
    toks = [t for t in norm.split() if len(t) >= 2 and t not in _STOPWORDS]
    if not toks:
        toks = norm.split()
    # Racinisation légère FR/EN + synonymes opérationnels (relancer/redémarrer/restart -> relan)
    out: set[str] = set()
    for t in toks:
        stem = t[:5] if len(t) > 5 else t
        out.add(_SYNONYM_MAP.get(stem, stem))
    return out


def _trigrams(norm: str) -> set[str]:
    padded = f" {norm} "
    if len(padded) < 3:
        return {padded}
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def lexical_similarity(norm_a: str, norm_b: str) -> float:
    """Similarité lexicale rapide (< 0,2 ms) combinant Jaccard racines + trigrammes."""
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0
    ta, tb = _token_set(norm_a), _token_set(norm_b)
    j_tok = len(ta & tb) / max(1, len(ta | tb))
    ga, gb = _trigrams(norm_a), _trigrams(norm_b)
    j_tri = len(ga & gb) / max(1, len(ga | gb))
    return round(0.58 * j_tok + 0.42 * j_tri, 4)


def cosine_similarity(vec_a: Optional[List[float]], vec_b: Optional[List[float]]) -> Optional[float]:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return None
    dot = 0.0
    na = 0.0
    nb = 0.0
    for a, b in zip(vec_a, vec_b):
        fa = float(a)
        fb = float(b)
        dot += fa * fb
        na += fa * fa
        nb += fb * fb
    if na <= 0.0 or nb <= 0.0:
        return None
    return max(0.0, min(1.0, dot / (math.sqrt(na) * math.sqrt(nb))))


async def compute_routine_embedding(text: str, timeout: float = 6.0) -> Optional[List[float]]:
    """Calcule un vecteur `bge-m3` compact via Ollama `/v1/embeddings` (timeout court, jamais bloquant)."""
    s = (text or "").strip()
    if not s:
        return None
    settings = get_settings()
    ep = (settings.embedding_endpoint or "http://127.0.0.1:11434/v1").strip().rstrip("/")
    if not ep.endswith("/v1"):
        ep = f"{ep}/v1"
    model = (settings.embedding_model or "bge-m3").strip()
    try:
        async with httpx.AsyncClient(timeout=timeout, verify=False, trust_env=False) as client:
            r = await client.post(
                f"{ep}/embeddings",
                json={"model": model, "input": s[:800]},
            )
            if r.status_code == 200:
                data = r.json().get("data") or []
                if data and isinstance(data[0].get("embedding"), list):
                    vec = data[0]["embedding"]
                    # Normalise L2 pour un cosinus direct rapide
                    norm_v = math.sqrt(sum(float(x) * float(x) for x in vec))
                    if norm_v > 0:
                        return [round(float(x) / norm_v, 5) for x in vec]
    except Exception:
        pass
    return None


async def lookup_learned_routine(
    db: Session,
    *,
    tenant_id: Optional[str],
    prompt: str,
    has_tools: bool = False,
    use_embeddings: bool = True,
) -> Dict[str, Any]:
    """Compare rapidement le prompt entrant aux routines réussies du tenant.

    Retourne :
      {
        "match_tier": "fast_replay" | "hint" | "miss",
        "similarity": float,
        "lexical_sim": float,
        "cosine_sim": Optional[float],
        "lookup_ms": int,
        "routine": Optional[Dict[str, Any]],
        "query_embedding": Optional[List[float]],
      }
    """
    t0 = time.perf_counter()
    norm_q = normalize_prompt(prompt)
    if not norm_q or len(norm_q) < 4 or is_destructive_prompt(prompt):
        return {
            "match_tier": "miss",
            "similarity": 0.0,
            "lexical_sim": 0.0,
            "cosine_sim": None,
            "lookup_ms": int((time.perf_counter() - t0) * 1000),
            "routine": None,
            "query_embedding": None,
        }

    q = db.query(LearnedRoutine)
    if tenant_id is not None:
        q = q.filter(LearnedRoutine.tenant_id == tenant_id)
    rows: List[LearnedRoutine] = (
        q.order_by(LearnedRoutine.last_used_at.desc())
        .limit(MAX_ROUTINES_PER_TENANT)
        .all()
    )
    if not rows:
        return {
            "match_tier": "miss",
            "similarity": 0.0,
            "lexical_sim": 0.0,
            "cosine_sim": None,
            "lookup_ms": int((time.perf_counter() - t0) * 1000),
            "routine": None,
            "query_embedding": None,
        }

    # Passe 1 : exact match instantané (< 1 ms)
    for row in rows:
        if row.prompt_norm == norm_q:
            # Ne renvoie un cache statique que si la requête actuelle y est éligible
            if row.kind == "static_qa" and not is_static_cache_eligible(prompt, has_tools=has_tools):
                continue
            if has_tools and row.kind == "static_qa":
                continue
            return {
                "match_tier": "fast_replay",
                "similarity": 1.0,
                "lexical_sim": 1.0,
                "cosine_sim": 1.0,
                "lookup_ms": int((time.perf_counter() - t0) * 1000),
                "routine": _serialize_routine(row),
                "query_embedding": row.embedding if isinstance(row.embedding, list) else None,
            }

    # Passe 2 : embeddings bge-m3 (uniquement si au moins 1 routine possède déjà un vecteur)
    has_any_vec = any(isinstance(r.embedding, list) and len(r.embedding) > 0 for r in rows)
    q_vec: Optional[List[float]] = None
    if use_embeddings and has_any_vec:
        q_vec = await compute_routine_embedding(prompt)

    best_row: Optional[LearnedRoutine] = None
    best_score = 0.0
    best_lex = 0.0
    best_cos: Optional[float] = None

    for row in rows:
        if has_tools and row.kind == "static_qa":
            continue
        if row.kind == "static_qa" and not is_static_cache_eligible(prompt, has_tools=has_tools):
            continue
        lex = lexical_similarity(norm_q, row.prompt_norm)
        cos = cosine_similarity(q_vec, row.embedding) if (q_vec and isinstance(row.embedding, list)) else None
        if cos is not None:
            # Si le cosinus sémantique est très fort (paraphrase ex. "relance l'appli" ↔ "redémarre le serveur"),
            # on favorise fortement le sémantique tout en conservant un poids lexical pour la précision.
            score = max(cos * 0.96, 0.75 * cos + 0.25 * lex)
        else:
            score = lex
        if score > best_score:
            best_score = score
            best_lex = lex
            best_cos = cos
            best_row = row

    lookup_ms = int((time.perf_counter() - t0) * 1000)
    best_score = round(best_score, 4)

    if best_row is None or best_score < HINT_THRESHOLD:
        return {
            "match_tier": "miss",
            "similarity": best_score,
            "lexical_sim": best_lex,
            "cosine_sim": round(best_cos, 4) if best_cos is not None else None,
            "lookup_ms": lookup_ms,
            "routine": None,
            "query_embedding": q_vec,
        }

    if best_row.kind == "static_qa":
        tier = "fast_replay" if best_score >= STATIC_CACHE_THRESHOLD else "hint"
    else:
        tier = "fast_replay" if best_score >= FAST_REPLAY_THRESHOLD else "hint"

    return {
        "match_tier": tier,
        "similarity": best_score,
        "lexical_sim": best_lex,
        "cosine_sim": round(best_cos, 4) if best_cos is not None else None,
        "lookup_ms": lookup_ms,
        "routine": _serialize_routine(best_row),
        "query_embedding": q_vec,
    }


def _serialize_routine(row: LearnedRoutine) -> Dict[str, Any]:
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "prompt_raw": row.prompt_raw,
        "prompt_norm": row.prompt_norm,
        "kind": row.kind,
        "routed_to": row.routed_to,
        "plan_steps": list(row.plan_steps or []),
        "tools_used": list(row.tools_used or []),
        "cached_reply": row.cached_reply,
        "hit_count": int(row.hit_count or 1),
        "success_count": int(row.success_count or 1),
    }


def touch_routine_hit(db: Session, routine_id: str) -> None:
    """Incrémente le compteur d'utilisation d'une routine rejouée avec succès."""
    try:
        row = db.query(LearnedRoutine).filter(LearnedRoutine.id == routine_id).first()
        if row:
            row.hit_count = int(row.hit_count or 0) + 1
            row.success_count = int(row.success_count or 0) + 1
            row.last_used_at = datetime.now(timezone.utc)
            db.commit()
    except Exception:
        db.rollback()


async def record_learned_routine(
    db: Session,
    *,
    tenant_id: Optional[str],
    prompt: str,
    kind: str,
    routed_to: str,
    plan_steps: Optional[List[Dict[str, Any]]] = None,
    tools_used: Optional[List[str]] = None,
    cached_reply: Optional[str] = None,
    precomputed_embedding: Optional[List[float]] = None,
    use_embeddings: bool = True,
) -> Optional[str]:
    """Enregistre ou met à jour une routine réussie en SQLite (auto-apprentissage continu)."""
    norm_p = normalize_prompt(prompt)
    if not norm_p or len(norm_p) < 4 or is_destructive_prompt(prompt):
        return None

    # Ne conserve une réponse en cache que pour `static_qa` réellement sûr et court
    safe_reply = (
        (cached_reply or "").strip()[:4000]
        if (kind == "static_qa" and cached_reply and is_static_cache_eligible(prompt))
        else None
    )

    compact_steps = [
        {
            "agent_key": str(s.get("agent_key") or ""),
            "objective": str(s.get("objective") or "")[:160],
            "tools": list(s.get("tools") or []),
        }
        for s in (plan_steps or [])
        if isinstance(s, dict) and s.get("agent_key")
    ]
    clean_tools = sorted({str(t).strip() for t in (tools_used or []) if str(t).strip()})

    try:
        existing = (
            db.query(LearnedRoutine)
            .filter(LearnedRoutine.tenant_id == tenant_id, LearnedRoutine.prompt_norm == norm_p)
            .first()
        )
        if existing:
            existing.kind = kind
            existing.routed_to = routed_to
            if compact_steps:
                existing.plan_steps = compact_steps
            if clean_tools:
                existing.tools_used = clean_tools
            if safe_reply:
                existing.cached_reply = safe_reply
            existing.success_count = int(existing.success_count or 0) + 1
            existing.last_used_at = datetime.now(timezone.utc)
            if not existing.embedding and use_embeddings:
                vec = precomputed_embedding or await compute_routine_embedding(prompt)
                if vec:
                    existing.embedding = vec
            db.commit()
            return existing.id

        vec = precomputed_embedding
        if vec is None and use_embeddings:
            vec = await compute_routine_embedding(prompt)

        rid = f"rtn-{uuid.uuid4().hex[:10]}"
        row = LearnedRoutine(
            id=rid,
            tenant_id=tenant_id,
            prompt_raw=(prompt or "").strip()[:1000],
            prompt_norm=norm_p[:1000],
            embedding=vec,
            kind=kind,
            routed_to=routed_to,
            plan_steps=compact_steps,
            tools_used=clean_tools,
            cached_reply=safe_reply,
            hit_count=1,
            success_count=1,
            last_used_at=datetime.now(timezone.utc),
        )
        db.add(row)
        db.commit()
        return rid
    except Exception:
        db.rollback()
        return None


def format_routine_hint(match: Dict[str, Any]) -> str:
    """Formate un indice ultra-compact (1-2 lignes EN) à injecter à l'Orchestrateur."""
    rtn = match.get("routine") or {}
    if not rtn:
        return ""
    pct = int(round(float(match.get("similarity") or 0.0) * 100))
    kind = rtn.get("kind") or "specialist"
    if kind == "dynamic_plan" and rtn.get("plan_steps"):
        chain_str = " -> ".join(
            f"{s['agent_key']}({','.join(s.get('tools') or []) or 'none'})"
            for s in rtn["plan_steps"]
        )
        return f"Past similar routine ({pct}% match): plan=[{chain_str}] (reuse/adapt)."
    if rtn.get("tools_used"):
        return f"Past similar routine ({pct}% match): target={rtn.get('routed_to')}, tools={rtn['tools_used']}."
    return f"Past similar routine ({pct}% match): target={rtn.get('routed_to')}."

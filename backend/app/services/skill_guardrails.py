"""Garde-fous déterministes pour les skills Nexus & adaptateur Tool Calling OpenAI.

Garantit une fiabilité de niveau production même sur les petits modèles locaux (T1..T4) :
1. `apply_finance_guardrail` : valide le JSON strict et vérifie `ht + tva == ttc`.
2. `apply_erp_guardrail` : empêche toute invention de SKU absent du message client et impose `validation_requise: true`.
3. `check_python_syntax` : détecte une SyntaxError via `ast.parse` pour déclencher une auto-réparation 1-coup.
4. `extract_openai_tool_calls` : normalise les `tool_calls` Ollama (ou JSON fallback petit modèle) au format strict OpenAI.
"""

from __future__ import annotations

import ast
import json
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple


def strip_think_tags(text: str) -> str:
    """Supprime les blocs `<think>...</think>` éventuellement émis par DeepSeek-R1 / Qwen3."""
    if not text:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Si un bloc `<think>` n'a pas été fermé avant la limite de tokens
    if "<think>" in cleaned.lower():
        cleaned = re.sub(r"<think>.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return cleaned.strip()


def strip_markdown_fence(text: str) -> str:
    raw = strip_think_tags(text or "")
    m = re.search(r"```(?:json|python|bash|sh)?\s*(.*?)```", raw, flags=re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else raw


def _extract_first_json_object(text: str) -> Optional[Dict[str, Any]]:
    cleaned = strip_markdown_fence(text)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    # Recherche du premier objet {...} équilibré
    start = cleaned.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for idx in range(start, len(cleaned)):
        ch = cleaned[idx]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(cleaned[start:idx + 1])
                        if isinstance(parsed, dict):
                            return parsed
                    except Exception:
                        return None
    return None


def _to_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    s = re.sub(r"[^\d,.\-]", "", s)
    if not s:
        return None
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    elif "," in s and "." in s:
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def apply_finance_guardrail(reply_text: str, user_input: str = "") -> str:
    """Force un JSON comptable propre et vérifie mathématiquement `ht + tva == ttc`."""
    obj = _extract_first_json_object(reply_text)
    if obj is None:
        return reply_text

    ht = _to_float(obj.get("ht"))
    tva = _to_float(obj.get("tva"))
    ttc = _to_float(obj.get("ttc"))

    # Normalise les nombres si parsables
    if ht is not None:
        obj["ht"] = int(ht) if ht.is_integer() else round(ht, 2)
    if tva is not None:
        obj["tva"] = int(tva) if tva.is_integer() else round(tva, 2)
    if ttc is not None:
        obj["ttc"] = int(ttc) if ttc.is_integer() else round(ttc, 2)

    # Contrôle arithmétique déterministe
    if ht is not None and tva is not None and ttc is not None:
        expected_ttc = round(ht + tva, 2)
        has_anomaly = abs(expected_ttc - ttc) > 0.01
        if "anomalie_calcul" in obj or "anomalie_calcul" in user_input.lower():
            obj["anomalie_calcul"] = has_anomaly

    return json.dumps(obj, ensure_ascii=False)


def apply_erp_guardrail(reply_text: str, user_input: str = "") -> str:
    """Force un JSON ERP strict, empêche l'invention de SKU absents du texte et garantit `validation_requise: true`."""
    obj = _extract_first_json_object(reply_text)
    if obj is None:
        return reply_text

    low_input = (user_input or "").lower()
    lignes = obj.get("lignes")
    if isinstance(lignes, list):
        for item in lignes:
            if not isinstance(item, dict):
                continue
            sku = item.get("sku")
            if sku is not None:
                sku_str = str(sku).strip()
                if not sku_str or sku_str.lower() in ("null", "none", "n/a", "inconnu", "manquant", "absent", "unknown"):
                    item["sku"] = None
                elif low_input and sku_str.lower() not in low_input:
                    # Le SKU n'apparaît nulle part dans le message source -> interdit d'inventer !
                    item["sku"] = None
            qte = _to_float(item.get("qte"))
            if qte is not None and qte.is_integer():
                item["qte"] = int(qte)

    obj["validation_requise"] = True
    return json.dumps(obj, ensure_ascii=False)


def check_python_syntax(reply_text: str) -> Tuple[bool, Optional[str]]:
    """Vérifie si le bloc de code Python présent dans la réponse compile en AST."""
    m = re.search(r"```python\s*(.*?)```", reply_text, flags=re.DOTALL | re.IGNORECASE)
    if not m:
        m = re.search(r"```\s*(def .+?)\s*```", reply_text, flags=re.DOTALL)
    if not m:
        # Si pas de bloc Python du tout mais commence par `def `
        if "def " in reply_text:
            code = reply_text[reply_text.index("def "):].strip()
        else:
            return True, None
    else:
        code = m.group(1).strip()

    try:
        ast.parse(code)
        return True, None
    except SyntaxError as exc:
        return False, f"SyntaxError ligne {exc.lineno}: {exc.msg}"


def apply_skill_guardrails(
    reply_text: str,
    skills: List[str],
    user_input: str = "",
    label: str = "",
) -> str:
    """Applique les garde-fous déterministes correspondant aux skills déclarées du nœud."""
    low_label = (label or "").lower()
    skill_set = set(skills or [])
    if "erp_draft" in skill_set or "odoo" in low_label or "erp" in low_label:
        if "json_strict" in skill_set or "{" in reply_text:
            return apply_erp_guardrail(reply_text, user_input)
    if "json_strict" in skill_set and ("facture" in low_label or "compta" in low_label or "finance" in low_label or "anomalie_calcul" in user_input.lower()):
        return apply_finance_guardrail(reply_text, user_input)
    if "json_strict" in skill_set and "devops" not in low_label:
        obj = _extract_first_json_object(reply_text)
        if obj is not None:
            return json.dumps(obj, ensure_ascii=False)
    return reply_text


def normalize_ollama_messages_for_tools(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convertit des messages OpenAI (y compris `developer`, `tool_calls` et `role: tool`) pour Ollama `/api/chat`."""
    out: List[Dict[str, Any]] = []
    for m in messages:
        role = m.get("role", "user")
        if role == "developer":
            role = "system"
        content = m.get("content")
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and item.get("type") in ("text", "input_text", "output_text"):
                    parts.append(str(item.get("text") or ""))
            content_str = "\n".join(p for p in parts if p)
        else:
            content_str = "" if content is None else str(content)

        entry: Dict[str, Any] = {"role": role, "content": content_str}

        if role == "assistant" and m.get("tool_calls"):
            ollama_tcs = []
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments", {})
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    except Exception:
                        parsed_args = {"raw": raw_args}
                elif isinstance(raw_args, dict):
                    parsed_args = raw_args
                else:
                    parsed_args = {}
                ollama_tcs.append({
                    "function": {
                        "name": fn.get("name", ""),
                        "arguments": parsed_args,
                    }
                })
            if ollama_tcs:
                entry["tool_calls"] = ollama_tcs

        if role == "tool":
            if m.get("name"):
                entry["tool_name"] = str(m["name"])
            if m.get("tool_call_id"):
                entry["tool_call_id"] = str(m["tool_call_id"])

        out.append(entry)
    return out


def extract_openai_tool_calls(
    ollama_msg: Dict[str, Any],
    allowed_tool_names: Optional[set[str]] = None,
) -> List[Dict[str, Any]]:
    """Extrait les `tool_calls` au format OpenAI strict depuis une réponse Ollama (avec fallback JSON texte)."""
    result: List[Dict[str, Any]] = []
    raw_calls = ollama_msg.get("tool_calls") or []

    for tc in raw_calls:
        fn = tc.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        if allowed_tool_names and name not in allowed_tool_names:
            continue
        args = fn.get("arguments", {})
        if isinstance(args, str):
            args_str = args
        else:
            args_str = json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False)
        result.append({
            "id": tc.get("id") or f"call_{uuid.uuid4().hex[:12]}",
            "type": "function",
            "function": {"name": name, "arguments": args_str},
        })

    if result:
        return result

    # Fallback pour petits modèles qui écrivent `{"name": "...", "arguments": {...}}` dans `content`
    content = (ollama_msg.get("content") or "").strip()
    if content and allowed_tool_names:
        obj = _extract_first_json_object(content)
        if obj:
            cand_name = str(obj.get("name") or obj.get("tool") or obj.get("function") or "").strip()
            if cand_name in allowed_tool_names:
                cand_args = obj.get("arguments") or obj.get("parameters") or obj.get("args") or {}
                if not isinstance(cand_args, dict):
                    cand_args = {}
                result.append({
                    "id": f"call_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {
                        "name": cand_name,
                        "arguments": json.dumps(cand_args, ensure_ascii=False),
                    },
                })
    return result

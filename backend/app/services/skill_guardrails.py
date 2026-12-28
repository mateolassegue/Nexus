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


_IDE_WRAPPER_TAG_RE = re.compile(
    r"<(?P<tag>current_datetime|system_reminder|system-reminder|environment_details|reminders|metadata|user_info|ide_opened_file|ide_selection|workspace_info|attached_files|context)\b[^>]*>.*?</(?P=tag)>",
    flags=re.DOTALL | re.IGNORECASE,
)
_SYSTEM_REMINDER_RE = re.compile(
    r"<(?P<tag>system_reminder|system-reminder|reminders)\b[^>]*>(?P<body>.*?)</(?P=tag)>",
    flags=re.DOTALL | re.IGNORECASE,
)
_UNCLOSED_IDE_TAG_RE = re.compile(
    r"<(?:system_reminder|system-reminder|environment_details|reminders)\b[^>]*>.*$",
    flags=re.DOTALL | re.IGNORECASE,
)
_TOOL_CALL_TAG_RE = re.compile(
    r"<(?:tool_call|function_call)\b[^>]*>\s*(.*?)\s*</(?:tool_call|function_call)>",
    flags=re.DOTALL | re.IGNORECASE,
)


def strip_ide_wrapper_tags(text: str) -> str:
    """Extrait le vrai message utilisateur en retirant les balises techniques injectées par les IDE/clients.

    Conserve le texte original en repli si le message ne contenait que des balises.
    """
    if not text:
        return ""
    cleaned = _IDE_WRAPPER_TAG_RE.sub("", text)
    cleaned = _UNCLOSED_IDE_TAG_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned if cleaned else text.strip()


def replace_user_prose_preserving_wrappers(raw_content: str, corrected_prose: str) -> str:
    """Remplace uniquement la prose utilisateur par `corrected_prose` tout en préservant les blocs techniques.

    Garantit qu'en VS Code (fichiers ouverts, sélection, contexte workspace), Open WebUI ou n8n,
    aucune pièce jointe ni balise de contexte n'est jamais effacée lors de la correction orthographique.
    """
    raw = raw_content or ""
    clean = (corrected_prose or "").strip()
    if not clean:
        return raw
    if not raw.strip():
        return clean

    # Collecte les blocs contextuels utiles (fichiers attachés, sélection, datetime, contexte, etc.)
    preserved_blocks: List[str] = []
    for m in _IDE_WRAPPER_TAG_RE.finditer(raw):
        tag_low = (m.group("tag") or "").lower()
        if tag_low in ("system_reminder", "system-reminder", "reminders"):
            continue
        preserved_blocks.append(m.group(0))

    if not preserved_blocks:
        return clean

    # Réassemble proprement : blocs de contexte préservés + prose corrigée
    return "\n\n".join([*preserved_blocks, clean])


def sanitize_user_message_for_model(
    text: str,
    allowed_tool_names: Optional[set[str]] = None,
    strip_all_reminders: bool = False,
) -> str:
    """Nettoie les blocs `<system_reminder>` susceptibles de perturber les modèles locaux.

    - Si `strip_all_reminders=True` (ex. modèles spécialistes non-outils ou retry propre), retire tous
      les `<system_reminder>` / `<reminders>`.
    - Sinon, supprime tout `<system_reminder>` qui cite un outil absent de `allowed_tool_names`
      (ex. `rename_chat` non fourni dans `tools`), afin d'éviter qu'un modèle n'hallucine un JSON brut.
    """
    if not text:
        return ""

    def _filter_reminder(match: re.Match[str]) -> str:
        if strip_all_reminders:
            return ""
        body = match.group("body") or ""
        low_body = body.lower()
        # Détecte les rappels demandant d'appeler un outil précis (`rename_chat`, `update_title`, etc.)
        if allowed_tool_names is not None:
            mentioned = re.findall(r"`([a-zA-Z_][a-zA-Z0-9_-]{2,64})`", body)
            tool_like = [
                m for m in mentioned
                if ("_" in m or "tool" in low_body or "call" in low_body or "calling" in low_body)
            ]
            if tool_like and any(t not in allowed_tool_names for t in tool_like):
                return ""
            if ("rename_chat" in low_body or "chat's title" in low_body or "chat title" in low_body) and "rename_chat" not in allowed_tool_names:
                return ""
        return match.group(0)

    out = _SYSTEM_REMINDER_RE.sub(_filter_reminder, text)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out if out else strip_ide_wrapper_tags(text)


def sanitize_tools_for_ollama(
    tools: Optional[List[Dict[str, Any]]],
) -> Tuple[List[Dict[str, Any]], set[str]]:
    """Normalise une liste d'outils OpenAI (format standard ou plat Responses API) pour Ollama.

    Supprime les champs/types non supportés qui provoquent HTTP 400 ou perturbent les modèles locaux.
    """
    if not tools:
        return [], set()

    clean_tools: List[Dict[str, Any]] = []
    valid_names: set[str] = set()

    for t in tools:
        if not isinstance(t, dict):
            continue
        t_type = str(t.get("type") or "function").strip().lower()
        fn_raw: Optional[Dict[str, Any]] = None
        if isinstance(t.get("function"), dict):
            fn_raw = t["function"]
        elif t_type == "function" and t.get("name"):
            # Format plat OpenAI Responses API : {"type": "function", "name": ..., "parameters": ...}
            fn_raw = t
        else:
            # Ignore les outils propriétaires non-function sans schéma (ex. web_search_preview, code_interpreter)
            continue

        name = str(fn_raw.get("name") or "").strip()
        if not name:
            continue

        desc = fn_raw.get("description")
        desc_str = "" if desc is None else str(desc)

        params = fn_raw.get("parameters")
        if not isinstance(params, dict):
            params = {"type": "object", "properties": {}}
        else:
            params = dict(params)
            if "type" not in params:
                params["type"] = "object"
            if params.get("properties") is None:
                params["properties"] = {}
            if params.get("required") is None:
                params.pop("required", None)

        clean_fn: Dict[str, Any] = {
            "name": name,
            "description": desc_str,
            "parameters": params,
        }
        clean_tools.append({"type": "function", "function": clean_fn})
        valid_names.add(name)

    return clean_tools, valid_names


_READONLY_USER_RE = re.compile(
    r"(touche\s+[àa]\s+rien|ne\s+touche\s+[àa]\s+rien|sans\s+(?:app?el(?:er|[ée])\s+d['’]|utiliser\s+d['’])?outil|"
    r"ne\s+modifi(?:e|ez)\s+(?:rien|pas)|do\s+not\s+(?:edit|modify|change|touch)|don['’]t\s+(?:edit|modify|touch)|"
    r"just\s+explain|explique\s+(?:seulement|uniquement|juste))",
    re.IGNORECASE,
)
_PROMISE_INTENT_RE = re.compile(
    r"\b(je\s+vais\s+(?:maintenant\s+|donc\s+|tout\s+de\s+suite\s+)?(?:ajouter|modifier|corriger|cr[ée]er|mettre\s+[àa]\s+jour|"
    r"lancer|ex[ée]cuter|v[ée]rifier|lire|regarder|impl[ée]menter|appliquer|d[ée]bugger|r[ée]parer|tester)|"
    r"i(?:'ll|\s+will)\s+(?:now\s+)?(?:add|update|edit|fix|create|run|check|modify|implement|apply|test)|"
    r"let\s+me\s+(?:add|update|edit|fix|create|run|check|modify|implement|apply|test))\b",
    re.IGNORECASE,
)
_CODE_DUMP_FIX_RE = re.compile(
    r"(voici\s+(?:la\s+correction|le\s+code\s+corrig[ée]|les?\s+modifications?)|"
    r"nous\s+devons\s+(?:corriger|modifier|mettre\s+[àa]\s+jour|nous\s+assurer)|"
    r"here\s+(?:is|are)\s+the\s+(?:fix|corrected|updated)|we\s+need\s+to\s+(?:fix|update|modify))",
    re.IGNORECASE,
)
_WRITE_TOOL_HINTS = (
    "write", "edit", "create", "replace", "patch", "apply", "save", "insert", "update_file",
)


def is_promise_without_tool_call(
    content: str,
    user_prompt: str,
    allowed_tool_names: Optional[set[str]] = None,
    has_tool_results: bool = False,
) -> bool:
    """Détecte quand un modèle local promet d'agir ou colle un correctif en chat au lieu d'appeler un outil disponible."""
    txt = strip_think_tags(content or "").strip()
    if not txt or not allowed_tool_names:
        return False
    if _READONLY_USER_RE.search(user_prompt or ""):
        return False

    has_write_tool = any(any(h in n.lower() for h in _WRITE_TOOL_HINTS) for n in allowed_tool_names)

    # Cas 1 : annonce « D'accord, je vais ajouter/corriger... » (courte ou suivie d'un bloc de code collé en chat) sans appel d'outil
    if _PROMISE_INTENT_RE.search(txt[:280]) and (len(txt) <= 340 or (has_write_tool and "```" in txt)):
        return True

    # Cas 2 : après un résultat d'outil (ex. pytest en échec), le modèle explique « Nous devons modifier/corriger... »
    # ou colle tout le code corrigé en Markdown au lieu d'appeler write_file/edit
    if has_tool_results and has_write_tool and _CODE_DUMP_FIX_RE.search(txt) and ("```" in txt or len(txt) <= 450):
        return True

    return False


def is_phantom_tool_json_leak(content: str, allowed_tool_names: Optional[set[str]] = None) -> bool:
    """Détecte si un modèle a sorti en texte brut un faux appel d'outil JSON non valide (ex. rename_chat absent)."""
    raw = strip_think_tags(content or "").strip()
    if not raw or not (raw.startswith("{") or raw.startswith("```") or "<tool_call" in raw.lower()):
        return False
    obj = _extract_first_json_object(raw)
    if not obj:
        return False
    cand_name = str(obj.get("name") or obj.get("tool") or "").strip()
    has_args = any(k in obj for k in ("arguments", "parameters", "args"))
    if cand_name and has_args:
        if allowed_tool_names is None or cand_name not in allowed_tool_names:
            return True
    return False


def normalize_ollama_messages_for_tools(
    messages: List[Dict[str, Any]],
    allowed_tool_names: Optional[set[str]] = None,
    strip_all_reminders: bool = False,
) -> List[Dict[str, Any]]:
    """Convertit des messages OpenAI (`developer`, `tool_calls`, `role: tool`, multimodal, wrappers IDE) pour Ollama.

    - Convertit `developer` → `system` et fusionne les messages `system` initiaux (évite les crashs de templates).
    - Retrouve automatiquement `tool_name` à partir de `tool_call_id` quand le client OpenAI omet `name`.
    - Filtre les `<system_reminder>` perturbateurs (ex. outils absents de `tools`).
    """
    call_id_to_name: Dict[str, str] = {}
    raw_out: List[Dict[str, Any]] = []

    for m in messages:
        role = str(m.get("role") or "user").strip().lower()
        if role == "developer":
            role = "system"
        elif role not in ("system", "user", "assistant", "tool"):
            role = "user"

        content = m.get("content")
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    itype = str(item.get("type") or "").lower()
                    if itype in ("text", "input_text", "output_text"):
                        parts.append(str(item.get("text") or ""))
                    elif itype in ("image_url", "input_image"):
                        parts.append("[image jointe]")
            content_str = "\n".join(p for p in parts if p)
        else:
            content_str = "" if content is None else str(content)

        if role == "user" and content_str:
            content_str = sanitize_user_message_for_model(
                content_str,
                allowed_tool_names=allowed_tool_names,
                strip_all_reminders=strip_all_reminders,
            )

        entry: Dict[str, Any] = {"role": role, "content": content_str}

        if role == "assistant" and m.get("tool_calls"):
            ollama_tcs = []
            for tc in m["tool_calls"]:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or tc.get("name") or "").strip()
                tc_id = str(tc.get("id") or tc.get("call_id") or "").strip()
                if tc_id and fn_name:
                    call_id_to_name[tc_id] = fn_name
                raw_args = fn.get("arguments", tc.get("arguments", {}))
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    except Exception:
                        parsed_args = {"raw": raw_args}
                elif isinstance(raw_args, dict):
                    parsed_args = raw_args
                else:
                    parsed_args = {}
                if not isinstance(parsed_args, dict):
                    parsed_args = {"value": parsed_args}
                if fn_name:
                    ollama_tcs.append({
                        "function": {
                            "name": fn_name,
                            "arguments": parsed_args,
                        }
                    })
            if ollama_tcs:
                entry["tool_calls"] = ollama_tcs

        if role == "tool":
            tc_id = str(m.get("tool_call_id") or m.get("call_id") or "").strip()
            t_name = str(m.get("name") or m.get("tool_name") or "").strip()
            if not t_name and tc_id and tc_id in call_id_to_name:
                t_name = call_id_to_name[tc_id]
            if t_name:
                entry["tool_name"] = t_name
            if tc_id:
                entry["tool_call_id"] = tc_id

        raw_out.append(entry)

    # Fusionne les messages `system` en un seul bloc en tête (compatibilité stricte tous modèles Ollama)
    sys_parts: List[str] = []
    non_sys: List[Dict[str, Any]] = []
    for entry in raw_out:
        if entry["role"] == "system":
            if entry["content"].strip():
                sys_parts.append(entry["content"].strip())
        else:
            non_sys.append(entry)

    out: List[Dict[str, Any]] = []
    if sys_parts:
        out.append({"role": "system", "content": "\n\n".join(sys_parts)})
    out.extend(non_sys)
    return out


_TRIPLE_FIELD_DOUBLE_RE = re.compile(r'(:\s*)"""([\s\S]*?)"""(?=\s*[,}])')
_TRIPLE_FIELD_SINGLE_RE = re.compile(r"(:\s*)'''([\s\S]*?)'''(?=\s*[,}])")
_TRIPLE_DOUBLE_QUOTE_RE = re.compile(r'(?<!\\)"""([\s\S]*?)(?<!\\)"""')
_TRIPLE_SINGLE_QUOTE_RE = re.compile(r"(?<!\\)'''([\s\S]*?)(?<!\\)'''")


def _clean_triple_quote_body(body: str, quote_seq: str) -> str:
    esc = '\\"' if quote_seq == '"""' else "\\'"
    raw_q = '"' if quote_seq == '"""' else "'"
    cleaned = body.replace(esc, raw_q)
    # Cas réel qwen2.5-coder : le modèle fusionne le """ d'ouverture JSON avec le """ de la docstring Python
    # ex. "content": """Docstring."""\nimport sqlite3\n...\n"""
    if cleaned.count(quote_seq) % 2 == 1:
        first_line = cleaned.lstrip().splitlines()[0] if cleaned.strip() else ""
        if first_line.endswith(quote_seq) and not first_line.startswith(quote_seq):
            cleaned = quote_seq + cleaned
    return cleaned


def _normalize_python_multiline_in_json(text: str) -> str:
    """Convertit les chaînes Python triple-guillemets (\"\"\"...\"\"\") émises dans un JSON d'outil en JSON RFC-8259 valide."""
    if '"""' not in text and "'''" not in text:
        return text

    dq = '"""'
    sq = "'''"
    out = _TRIPLE_FIELD_DOUBLE_RE.sub(
        lambda m: m.group(1) + json.dumps(_clean_triple_quote_body(m.group(2), dq), ensure_ascii=False),
        text,
    )
    out = _TRIPLE_FIELD_SINGLE_RE.sub(
        lambda m: m.group(1) + json.dumps(_clean_triple_quote_body(m.group(2), sq), ensure_ascii=False),
        out,
    )
    out = _TRIPLE_DOUBLE_QUOTE_RE.sub(
        lambda m: json.dumps(_clean_triple_quote_body(m.group(1), dq), ensure_ascii=False),
        out,
    )
    out = _TRIPLE_SINGLE_QUOTE_RE.sub(
        lambda m: json.dumps(_clean_triple_quote_body(m.group(1), sq), ensure_ascii=False),
        out,
    )
    return out


def _parse_relaxed_tool_json(raw: str) -> Any:
    """Parse un JSON d'appel d'outil même si le modèle local a utilisé des triple-guillemets Python ou des fences."""
    cleaned = strip_markdown_fence(raw or "").strip()
    if not cleaned:
        return None
    for candidate in (cleaned, _normalize_python_multiline_in_json(cleaned)):
        try:
            return json.loads(candidate)
        except Exception:
            obj = _extract_first_json_object(candidate)
            if obj is not None:
                return obj
    return None


def _append_tool_call_from_dict(
    obj: Dict[str, Any],
    allowed_tool_names: Optional[set[str]],
    result: List[Dict[str, Any]],
) -> None:
    cand_name = str(obj.get("name") or obj.get("tool") or obj.get("function") or "").strip()
    if isinstance(obj.get("function"), dict):
        cand_name = str(obj["function"].get("name") or cand_name).strip()
        cand_args = obj["function"].get("arguments", {})
    else:
        cand_args = obj.get("arguments")
        if cand_args is None:
            cand_args = obj.get("parameters")
        if cand_args is None:
            cand_args = obj.get("args")
        if cand_args is None:
            cand_args = {}
    if not cand_name:
        return
    if allowed_tool_names and cand_name not in allowed_tool_names:
        return
    if isinstance(cand_args, str):
        try:
            parsed = json.loads(cand_args)
            args_str = json.dumps(parsed if isinstance(parsed, dict) else {"value": parsed}, ensure_ascii=False)
        except Exception:
            args_str = cand_args
    else:
        args_str = json.dumps(cand_args if isinstance(cand_args, dict) else {}, ensure_ascii=False)
    result.append({
        "id": str(obj.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
        "type": "function",
        "function": {
            "name": cand_name,
            "arguments": args_str,
        },
    })


def extract_openai_tool_calls(
    ollama_msg: Dict[str, Any],
    allowed_tool_names: Optional[set[str]] = None,
) -> List[Dict[str, Any]]:
    """Extrait les `tool_calls` au format OpenAI strict depuis une réponse Ollama.

    Supporte :
    1. `ollama_msg["tool_calls"]` natifs (un ou plusieurs appels).
    2. Blocs `<tool_call>{...}</tool_call>` / `<function_call>{...}</function_call>` (Qwen / Hermes).
    3. Fallback JSON objet ou tableau `[{"name": "...", "arguments": {...}}]` dans `content`.
    """
    result: List[Dict[str, Any]] = []
    raw_calls = ollama_msg.get("tool_calls") or []

    for tc in raw_calls:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        name = str(fn.get("name") or tc.get("name") or "").strip()
        if not name:
            continue
        if allowed_tool_names and name not in allowed_tool_names:
            continue
        args = fn.get("arguments", tc.get("arguments", {}))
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

    content = strip_think_tags(ollama_msg.get("content") or "").strip()
    if not content or not allowed_tool_names:
        return result

    # 2. Blocs <tool_call>...</tool_call> ou <function_call>...</function_call> (multi-appels supportés)
    tag_matches = _TOOL_CALL_TAG_RE.findall(content)
    for block in tag_matches:
        parsed_blk = _parse_relaxed_tool_json(block)
        if isinstance(parsed_blk, dict):
            _append_tool_call_from_dict(parsed_blk, allowed_tool_names, result)
        elif isinstance(parsed_blk, list):
            for item in parsed_blk:
                if isinstance(item, dict):
                    _append_tool_call_from_dict(item, allowed_tool_names, result)
    if result:
        return result

    # 3. Fallback JSON tableau ou objet unique dans `content` (supporte aussi les triple-guillemets Python)
    parsed_any = _parse_relaxed_tool_json(content)
    if isinstance(parsed_any, list):
        for item in parsed_any:
            if isinstance(item, dict):
                _append_tool_call_from_dict(item, allowed_tool_names, result)
    elif isinstance(parsed_any, dict):
        _append_tool_call_from_dict(parsed_any, allowed_tool_names, result)
    return result

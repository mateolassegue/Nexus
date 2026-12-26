"""Agent Recherche Web & Temps Réel natif Nexus (zéro clé API requise).

Fournit en < 1 seconde des données en direct fiables à `agent-web-search` :
- Météo temps réel & prévisions du jour (Open-Meteo Geocoding + Forecast, 100 % gratuit, zéro clé API)
- Actualités récentes en français (Google News RSS)
- Connaissances factuelles & définitions (Wikipedia FR API + DuckDuckGo Instant Answer)
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import html
import re
from typing import Any, Dict, List, Optional
import urllib.parse

import httpx

_WEATHER_RE = re.compile(
    r"\b(m[ée]t[ée]o|temps\s+qu['’]il\s+fait|temp[ée]rature|pr[ée]visions?\s+m[ée]t[ée]o|va[- ]t[- ]il\s+pleuvoir|pluie\s+aujourd|weather|forecast)\b",
    re.IGNORECASE,
)

_WMO_CODES_FR: Dict[int, str] = {
    0: "Ciel dégagé",
    1: "Principalement dégagé",
    2: "Partiellement nuageux",
    3: "Couvert",
    45: "Brouillard",
    48: "Brouillard givrant",
    51: "Bruine légère",
    53: "Bruine modérée",
    55: "Bruine dense",
    61: "Pluie légère",
    63: "Pluie modérée",
    65: "Pluie forte",
    71: "Chute de neige légère",
    73: "Chute de neige modérée",
    75: "Chute de neige forte",
    80: "Averses légères",
    81: "Averses modérées",
    82: "Averses violentes",
    95: "Orage",
    96: "Orage avec grêle légère",
    99: "Orage avec forte grêle",
}

_CITY_ALIASES: Dict[str, str] = {
    "londre": "Londres",
    "london": "Londres",
    "marseil": "Marseille",
    "bruxelle": "Bruxelles",
    "geneve": "Genève",
    "new york": "New York",
    "st etienne": "Saint-Étienne",
    "saint etienne": "Saint-Étienne",
    "aix": "Aix-en-Provence",
    "strasbourg": "Strasbourg",
}

_STOP_CITY_WORDS = {
    "aujourd", "aujourd'hui", "aujoud'hui", "aujourdhui", "aujoudhui",
    "demain", "maintenant", "actuellement", "ce", "jour", "soir", "matin",
    "semaine", "ici", "moi", "stp", "svp", "merci", "s'il", "plait", "plaît",
    "fait", "il", "quel", "quelle", "temps", "meteo", "météo", "et", "pour",
    "en", "ce", "moment",
}

_CITY_PREP_RE = re.compile(
    r"(?:\b(?:à|a|pour|sur|en|dans|de|in|for)\s+|\bd['’])"
    r"([a-zà-öø-ÿ][a-zà-öø-ÿ\-'’ ]{1,36})",
    re.IGNORECASE,
)


def is_weather_query(query: str) -> bool:
    return bool(_WEATHER_RE.search(query or ""))


def extract_city_from_query(query: str, default_city: str = "Paris") -> str:
    """Extrait une ville d'une requête météo (minuscules, sans accents, fautes de frappe, suivis)."""
    text = (query or "").strip()
    candidates: List[str] = []
    for m in _CITY_PREP_RE.finditer(text):
        raw = re.split(r"[,.;:!?\n]", m.group(1))[0].strip()
        words = []
        for w in raw.split():
            low = w.lower().replace("’", "'").strip("'\"- ")
            if low in _STOP_CITY_WORDS or low.startswith("aujoud") or low.startswith("aujourd"):
                break
            words.append(w.strip("'\" "))
        if words:
            cand = " ".join(words[:3]).strip()
            low_c = cand.lower()
            if low_c not in _STOP_CITY_WORDS and len(low_c) >= 2:
                candidates.append(_CITY_ALIASES.get(low_c, cand))

    if candidates:
        # Préfère le dernier candidat valide (ex. "quelle météo fait il a londre aujourd'hui" -> "Londres")
        return candidates[-1]

    # Suivi très court contenant juste un nom de ville ("londre ?", "et lyon ?")
    stripped = re.sub(r"^(?:et\s+|pour\s+|à\s+|a\s+|sur\s+)+", "", text, flags=re.IGNORECASE)
    stripped = re.split(r"[,.;:!?\n]", stripped)[0].strip()
    words = [
        w for w in stripped.split()
        if w.lower().replace("’", "'") not in _STOP_CITY_WORDS
    ]
    if 1 <= len(words) <= 2 and len(text) <= 32:
        cand = " ".join(words)
        if len(cand) >= 3 and not is_weather_query(cand):
            return _CITY_ALIASES.get(cand.lower(), cand)

    return (default_city or "").strip() or "Paris"


async def _fetch_open_meteo(client: httpx.AsyncClient, city: str) -> Optional[Dict[str, Any]]:
    try:
        q = urllib.parse.quote(city)
        r_geo = await client.get(
            f"https://geocoding-api.open-meteo.com/v1/search?name={q}&count=1&language=fr&format=json",
            timeout=5.0,
        )
        if r_geo.status_code != 200:
            return None
        results = r_geo.json().get("results") or []
        if not results:
            return None
        place = results[0]
        lat, lon = place["latitude"], place["longitude"]
        resolved_name = place.get("name") or city
        country = place.get("country") or ""

        r_wx = await client.get(
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m"
            "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code"
            "&timezone=auto&forecast_days=2",
            timeout=5.0,
        )
        if r_wx.status_code != 200:
            return None
        wx = r_wx.json()
        cur = wx.get("current") or {}
        daily = wx.get("daily") or {}
        wmo = int(cur.get("weather_code") or 0)
        desc = _WMO_CODES_FR.get(wmo, f"Code météo {wmo}")
        t_cur = cur.get("temperature_2m")
        t_app = cur.get("apparent_temperature")
        hum = cur.get("relative_humidity_2m")
        wind = cur.get("wind_speed_10m")
        tmax = (daily.get("temperature_2m_max") or [None])[0]
        tmin = (daily.get("temperature_2m_min") or [None])[0]
        pop = (daily.get("precipitation_probability_max") or [None])[0]
        obs_time = cur.get("time") or datetime.now().strftime("%Y-%m-%d %H:%M")

        loc_lbl = f"{resolved_name} ({country})" if country else resolved_name
        ctx = (
            f"[Source temps réel : Open-Meteo · {obs_time}]\n"
            f"Lieu : {loc_lbl}\n"
            f"Conditions actuelles : {desc}\n"
            f"Température actuelle : {t_cur} °C (ressenti {t_app} °C)\n"
            f"Humidité : {hum} % | Vent : {wind} km/h\n"
            f"Prévisions aujourd'hui : Min {tmin} °C / Max {tmax} °C | Probabilité de précipitations : {pop} %"
        )
        return {
            "summary_label": f"Météo en direct ({resolved_name} : {t_cur} °C, {desc})",
            "sources_count": 1,
            "context_text": ctx,
            "city": resolved_name,
        }
    except Exception:
        return None


async def _fetch_google_news_rss(client: httpx.AsyncClient, query: str, limit: int = 5) -> List[str]:
    try:
        q = urllib.parse.quote(query[:120])
        r = await client.get(
            f"https://news.google.com/rss/search?q={q}&hl=fr&gl=FR&ceid=FR:fr",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5.0,
        )
        if r.status_code != 200:
            return []
        items = re.findall(r"<item>(.*?)</item>", r.text, re.S)[:limit]
        out: List[str] = []
        for it in items:
            t_m = re.search(r"<title>(.*?)</title>", it, re.S)
            d_m = re.search(r"<pubDate>(.*?)</pubDate>", it, re.S)
            if not t_m:
                continue
            title = html.unescape(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", t_m.group(1))).strip()
            pub = (d_m.group(1).strip() if d_m else "")[:22]
            if title:
                out.append(f"- [Actualité · {pub}] {title}")
        return out
    except Exception:
        return []


async def _fetch_wikipedia_fr(client: httpx.AsyncClient, query: str, limit: int = 3) -> List[str]:
    try:
        q = urllib.parse.quote(query[:100])
        r = await client.get(
            f"https://fr.wikipedia.org/w/api.php?action=query&list=search&srsearch={q}&format=json&srlimit={limit}",
            headers={"User-Agent": "NexusLocalAI/1.0"},
            timeout=5.0,
        )
        if r.status_code != 200:
            return []
        hits = (r.json().get("query") or {}).get("search") or []
        out: List[str] = []
        for h in hits[:limit]:
            title = h.get("title") or ""
            snip = html.unescape(re.sub(r"<[^>]+>", "", h.get("snippet") or "")).strip()
            if title and snip:
                out.append(f"- [Wikipedia : {title}] {snip}")
        return out
    except Exception:
        return []


async def _fetch_ddg_instant(client: httpx.AsyncClient, query: str) -> List[str]:
    try:
        q = urllib.parse.quote(query[:120])
        r = await client.get(
            f"https://api.duckduckgo.com/?q={q}&format=json&no_html=1&skip_disambig=1",
            headers={"User-Agent": "NexusLocalAI/1.0"},
            timeout=4.0,
        )
        if r.status_code != 200:
            return []
        d = r.json()
        out: List[str] = []
        abstract = (d.get("AbstractText") or "").strip()
        if abstract:
            src = d.get("AbstractSource") or "DuckDuckGo"
            out.append(f"- [{src}] {abstract[:400]}")
        ans = (d.get("Answer") or "").strip()
        if ans:
            out.append(f"- [Réponse directe] {ans}")
        return out
    except Exception:
        return []


async def fetch_live_web_context(query: str, default_city: str = "Paris") -> Dict[str, Any]:
    """Récupère les informations web/météo en direct pour `agent-web-search`."""
    transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0")
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, trust_env=False, transport=transport) as client:
        # 1. Requête météo en direct (Open-Meteo)
        if is_weather_query(query):
            city = extract_city_from_query(query, default_city=default_city)
            wx = await _fetch_open_meteo(client, city)
            if wx:
                return wx

        # 2. Recherche web multi-sources en parallèle (Google News RSS + Wikipedia FR + DDG Instant)
        clean_q = re.sub(
            r"\b(cherche|recherche|trouve|donne[- ]moi|dis[- ]moi|sur\s+internet|sur\s+le\s+web)\b",
            "",
            query or "",
            flags=re.IGNORECASE,
        ).strip() or (query or "").strip()

        news_res, wiki_res, ddg_res = await asyncio.gather(
            _fetch_google_news_rss(client, clean_q, limit=5),
            _fetch_wikipedia_fr(client, clean_q, limit=3),
            _fetch_ddg_instant(client, clean_q),
            return_exceptions=True,
        )

        lines: List[str] = []
        for bucket in (ddg_res, news_res, wiki_res):
            if isinstance(bucket, list):
                lines.extend(bucket)

        if not lines:
            return {
                "summary_label": "Aucun résultat web temps réel disponible (mode hors-ligne)",
                "sources_count": 0,
                "context_text": "",
            }

        now_str = datetime.now().strftime("%d/%m/%Y %H:%M")
        ctx = f"[Résultats Recherche Web en direct · {now_str}]\n" + "\n".join(lines[:10])
        return {
            "summary_label": f"{len(lines[:10])} source(s) web temps réel récupérée(s)",
            "sources_count": len(lines[:10]),
            "context_text": ctx,
        }

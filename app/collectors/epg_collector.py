# app/collectors/epg_collector.py
"""
Conector 3 (Oficial): Grades EPG de TV Fechada e Streaming.
  - Globo EPG: SporTV, SporTV 2, SporTV 3, Premiere e Globo (ge.globo.com/programacao + JSON feeds)
  - ESPN / Disney+ EPG: API pública oficial de programação/placares ESPN Brasil + fallback Playwright headless.
Prioriza 100% requisições JSON diretas; utiliza Playwright (headless conforme configuração) apenas quando necessário.
"""
import re
import json
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Tuple

from bs4 import BeautifulSoup

from app.config import TIMEZONE_NAME
from app.database import get_all_settings
from app.collectors.base import build_http_session, fetch_page_with_playwright
from app.log_manager import get_logger

logger = get_logger("EPGCollector")
BRT = ZoneInfo(TIMEZONE_NAME)

# Endpoints JSON públicos oficiais da ESPN por liga (retornam broadcasts/emissoras reais!)
ESPN_SCOREBOARD_FEEDS = [
    ("FUT BRASILEIRO A", "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.1/scoreboard"),
    ("FUT BRASILEIRO B", "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.2/scoreboard"),
    ("FUT COPA DO BRASIL", "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.copa_do_brazil/scoreboard"),
    ("FUT LIBERTADORES", "https://site.api.espn.com/apis/site/v2/sports/soccer/conmebol.libertadores/scoreboard"),
    ("FUT SUL-AMERICANA", "https://site.api.espn.com/apis/site/v2/sports/soccer/conmebol.sudamericana/scoreboard"),
    ("FUT CHAMPIONS LEAGUE", "https://site.api.espn.com/apis/site/v2/sports/soccer/uefa.champions/scoreboard"),
    ("FUT PREMIER LEAGUE", "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/scoreboard"),
    ("FUT LA LIGA", "https://site.api.espn.com/apis/site/v2/sports/soccer/esp.1/scoreboard"),
    ("BAS NBA", "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"),
    ("TEN ATP", "https://site.api.espn.com/apis/site/v2/sports/tennis/atp/scoreboard"),
    ("AUT FORMULA 1", "https://site.api.espn.com/apis/site/v2/sports/racing/f1/scoreboard"),
]


def collect_espn_epg_events(target_date_iso: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Coleta grade esportiva oficial ESPN / Disney+ via JSON APIs oficiais da ESPN."""
    settings = get_all_settings()
    timeout = int(settings.get("request_timeout_sec", 30))
    sess = build_http_session(timeout_sec=timeout)

    date_compact = target_date_iso.replace("-", "")
    events: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for comp_name, base_url in ESPN_SCOREBOARD_FEEDS:
        try:
            resp = sess.get(base_url, params={"dates": date_compact, "lang": "pt", "region": "br"}, timeout=min(timeout, 12))
            if resp.status_code != 200:
                continue
            payload = resp.json()
            for ev in payload.get("events", []):
                ev_date_raw = ev.get("date", "")
                if not ev_date_raw:
                    continue
                try:
                    dt_brt = datetime.fromisoformat(ev_date_raw.replace("Z", "+00:00")).astimezone(BRT)
                except Exception:
                    continue
                if dt_brt.strftime("%Y-%m-%d") != target_date_iso:
                    continue

                competitions = ev.get("competitions", [])
                comp_obj = competitions[0] if competitions else {}
                competitors = comp_obj.get("competitors", [])

                home_team = ""
                away_team = ""
                for c in competitors:
                    team_name = (c.get("team") or {}).get("displayName") or (c.get("athlete") or {}).get("displayName") or ""
                    if c.get("homeAway") == "home":
                        home_team = team_name
                    elif c.get("homeAway") == "away":
                        away_team = team_name

                if not home_team:
                    home_team = ev.get("shortName") or ev.get("name") or ""

                # Extrai emissoras oficiais registradas na transmissão
                broadcasters: List[str] = []
                for bc in comp_obj.get("broadcasts", []):
                    for nm in bc.get("names", []):
                        if nm and nm not in broadcasters:
                            broadcasters.append(nm)
                for gbc in comp_obj.get("geoBroadcasts", []):
                    nm = (gbc.get("media") or {}).get("shortName") or ""
                    if nm and nm not in broadcasters:
                        broadcasters.append(nm)

                if not broadcasters:
                    broadcasters = ["Disney+"]

                ev_link = ""
                for lnk in ev.get("links", []):
                    if lnk.get("href"):
                        ev_link = lnk["href"]
                        break

                for bc_name in broadcasters:
                    events.append({
                        "DATA": dt_brt.strftime("%d/%m/%Y"),
                        "HORA": dt_brt.strftime("%H:%M"),
                        "EMISSORA": bc_name,
                        "TIME CASA": home_team,
                        "TIME VISITANTE": away_team,
                        "CAMPEONATO": comp_name,
                        "raw_title": ev.get("name", ""),
                        "source_url": ev_link or "https://www.espn.com.br/programacao",
                    })
        except Exception as exc:
            logger.warning(f"ESPN feed [{comp_name}] erro: {exc}")

    # Fallback opcional na página de programação ESPN Brasil via Playwright caso feeds JSON retornem vazio
    if not events:
        try:
            res = fetch_page_with_playwright("https://www.espn.com.br/programacao", capture_xhr=True, wait_ms=2000)
            if res["success"]:
                events.extend(_parse_generic_epg_html(res["html"], target_date_iso, "ESPN", res["final_url"]))
        except Exception as exc:
            warnings.append(f"ESPN Playwright fallback: {exc}")

    logger.info(f"ESPN / Disney+ EPG: {len(events)} eventos coletados para {target_date_iso}.")
    return events, warnings


def collect_globo_epg_events(target_date_iso: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Coleta grade oficial Globo / SporTV / Premiere via feeds JSON oficiais da Globo (grade)
    com fallback automático para Playwright (ge.globo.com/programacao).
    """
    settings = get_all_settings()
    timeout = int(settings.get("request_timeout_sec", 30))
    sess = build_http_session(timeout_sec=timeout)

    dt = datetime.strptime(target_date_iso, "%Y-%m-%d")
    target_date_br = dt.strftime("%d/%m/%Y")
    events: List[Dict[str, Any]] = []
    warnings: List[str] = []

    # 1. API JSON oficial da agenda esportiva ge.globo (quando acessível)
    globo_endpoints = [
        f"https://api.globoesporte.globo.com/agenda/jogos/{target_date_iso}",
        f"https://ge.globo.com/programacao/",
    ]

    for url in globo_endpoints:
        try:
            resp = sess.get(url, timeout=min(timeout, 14))
            if resp.status_code != 200:
                continue
            ctype = (resp.headers.get("content-type") or "").lower()
            if "json" in ctype:
                events.extend(_parse_globo_json(resp.json(), target_date_br, target_date_iso, url))
                if events:
                    break
            else:
                events.extend(_parse_generic_epg_html(resp.text, target_date_iso, "SporTV", url))
                if events:
                    break
        except Exception as exc:
            logger.warning(f"Globo EPG endpoint {url} indisponível: {exc}")

    # 2. Fallback Playwright (headless conforme configuração) se HTML estático não trouxe eventos
    if not events:
        try:
            res = fetch_page_with_playwright(
                "https://ge.globo.com/programacao/",
                capture_xhr=True,
                wait_ms=2200,
            )
            if res["success"]:
                for x in res.get("xhr_json", []):
                    events.extend(_parse_globo_json(x.get("data"), target_date_br, target_date_iso, x.get("url", res["final_url"])))
                if not events:
                    events.extend(_parse_generic_epg_html(res["html"], target_date_iso, "SporTV", res["final_url"]))
            elif res.get("error"):
                warnings.append(f"Globo EPG Playwright: {res['error']}")
        except Exception as exc:
            warnings.append(f"Globo EPG fallback erro: {exc}")

    logger.info(f"Globo / SporTV / Premiere EPG: {len(events)} eventos coletados para {target_date_iso}.")
    return events, warnings


def _parse_globo_json(data: Any, target_date_br: str, target_date_iso: str, source_url: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []

    def _walk(node: Any):
        if isinstance(node, list):
            for item in node:
                _walk(item)
        elif isinstance(node, dict):
            equipes = node.get("equipes") or {}
            mandante = (equipes.get("mandante") or {}).get("nome_popular") if isinstance(equipes, dict) else None
            visitante = (equipes.get("visitante") or {}).get("nome_popular") if isinstance(equipes, dict) else None
            hora = node.get("hora_realizacao") or node.get("horario") or ""
            data_r = str(node.get("data_realizacao") or node.get("data") or "")
            if mandante and visitante and (not data_r or target_date_iso in data_r or target_date_br in data_r):
                comp = ""
                if isinstance(node.get("campeonato"), dict):
                    comp = node["campeonato"].get("nome") or ""
                elif isinstance(node.get("campeonato"), str):
                    comp = node["campeonato"]
                transm = node.get("transmissao") or node.get("canais") or []
                channels = []
                if isinstance(transm, list):
                    for t in transm:
                        cname = t.get("nome") if isinstance(t, dict) else str(t)
                        if cname:
                            channels.append(cname)
                elif isinstance(transm, dict) and transm.get("nome"):
                    channels.append(transm["nome"])
                elif isinstance(transm, str) and transm.strip():
                    channels.append(transm.strip())
                if not channels:
                    channels = ["SporTV"]
                for ch in channels:
                    found.append({
                        "DATA": target_date_br,
                        "HORA": str(hora)[:5] if hora else "00:00",
                        "EMISSORA": ch,
                        "TIME CASA": str(mandante).strip(),
                        "TIME VISITANTE": str(visitante).strip(),
                        "CAMPEONATO": comp,
                        "source_url": source_url,
                    })
                return
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)

    _walk(data)
    return found


def _parse_generic_epg_html(html: str, target_date_iso: str, default_broadcaster: str, source_url: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    if not html:
        return found
    dt = datetime.strptime(target_date_iso, "%Y-%m-%d")
    target_date_br = dt.strftime("%d/%m/%Y")
    soup = BeautifulSoup(html, "html.parser")

    # Tenta JSON-LD primeiro
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            j = json.loads(script.string or "{}")
            items = j if isinstance(j, list) else [j]
            for it in items:
                if isinstance(it, dict) and "Event" in str(it.get("@type", "")):
                    st = str(it.get("startDate") or "")
                    if target_date_iso in st or target_date_br in st:
                        found.append({
                            "DATA": st or target_date_br,
                            "EMISSORA": default_broadcaster,
                            "raw_title": it.get("name", ""),
                            "CAMPEONATO": (it.get("superEvent") or {}).get("name", "") if isinstance(it.get("superEvent"), dict) else "",
                            "source_url": it.get("url") or source_url,
                        })
        except Exception:
            continue

    if found:
        return found

    # Fallback: cards/linhas contendo horário HH:MM e confronto "A x B"
    for elem in soup.select("tr, article, li, [class*='program'], [class*='event'], [class*='match']"):
        txt = " ".join(elem.get_text(" ", strip=True).split())
        if len(txt) < 12 or len(txt) > 280:
            continue
        m_time = re.search(r"\b(\d{2}:\d{2})\b", txt)
        m_match = re.search(r"([A-Za-zÀ-ÿ0-9 .'-]{2,36})\s+(?:x|X|vs\.?)\s+([A-Za-zÀ-ÿ0-9 .'-]{2,36})", txt)
        if m_time and m_match:
            bc = default_broadcaster
            for known in ("SporTV 3", "SporTV 2", "SporTV", "Premiere", "Globo", "ESPN 4", "ESPN 3", "ESPN 2", "ESPN", "Disney+"):
                if known.lower() in txt.lower():
                    bc = known
                    break
            found.append({
                "DATA": target_date_br,
                "HORA": m_time.group(1),
                "EMISSORA": bc,
                "TIME CASA": m_match.group(1).strip(),
                "TIME VISITANTE": m_match.group(2).strip(),
                "CAMPEONATO": "",
                "raw_title": txt[:180],
                "source_url": source_url,
            })
    return found

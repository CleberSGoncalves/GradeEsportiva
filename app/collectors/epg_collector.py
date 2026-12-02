# app/collectors/epg_collector.py
"""
Conector 3 (Oficial): Grades EPG de TV Fechada e Streaming.
  - Globo Agenda Oficial (https://ge.globo.com/agenda/): extrai window.dataSportsSchedule
    com confrontos oficiais e liveWatchSources (SporTV, Premiere, Globo, Ge TV, CazéTV, Prime Video, etc.).
  - ESPN / Disney+ Oficial: consome feeds JSON oficiais ESPN por liga/modalidade com emissoras reais.
Respeita headless_mode: quando headless_mode=False (Modo Visual), navega via Playwright
capturando frames ao vivo para o Monitor Visual do Dashboard.
"""
import re
import json
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Tuple

from bs4 import BeautifulSoup

from app.config import TIMEZONE_NAME
from app.database import get_all_settings
from app.collectors.base import build_http_session, fetch_page_with_playwright, update_live_api_frame
from app.log_manager import get_logger

logger = get_logger("EPGCollector")
BRT = ZoneInfo(TIMEZONE_NAME)

NON_BROADCASTER_LABELS = {
    "cartola", "cartola fc", "cartola express", "apostas", "betano", "superbet",
    "ingressos", "tempo real", "acompanhe", "ge.globo tempo real",
}

# Whitelist estrita de emissoras válidas no Brasil / LATAM (bloqueia RSNs locais dos EUA como MavsTV, KFAA-TV, Bucks App, MNMT, KSBI)
BRAZIL_BROADCASTER_PATTERNS = re.compile(
    r"^(?:"
    r"espn(?:\s*[1-6]|\s+brasil|\s+extra)?|"
    r"disney\+|disney\s+plus|star\+|"
    r"sportv(?:\s*[1-4])?|premiere(?:\s*\d+|\s+clubes|\s+fc)?|"
    r"globo|tv\s+globo|ge\.globo|ge\s+tv|globoplay|"
    r"caz[eé]\s*tv|canal\s+goat|goat|"
    r"prime\s+video|amazon\s+prime(?:\s+video)?|"
    r"tnt(?:\s+sports)?|max|hbo\s+max|paramount\+|"
    r"band(?:\s*sports)?|record|sbt|cultura|redetv|"
    r"nsports|lnf\s*tv|combate|nosso\s+futebol|zapping|"
    r"apple\s+tv\+|fifa\+|onefootball|ufc\s+fight\s+pass|f1\s*tv|"
    r"nba\s+league\s+pass|youtube(?:\s+.+)?|dazn"
    r")$",
    re.IGNORECASE,
)


def is_valid_brazil_broadcaster(name: str) -> bool:
    clean = re.sub(r"\s+", " ", str(name or "")).strip()
    if not clean:
        return False
    return bool(BRAZIL_BROADCASTER_PATTERNS.match(clean))

ESPN_SCOREBOARD_FEEDS = [
    ("FUT BRASILEIRO A", "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.1/scoreboard"),
    ("FUT BRASILEIRO B", "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.2/scoreboard"),
    ("FUT COPA DO BRASIL", "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.copa_do_brazil/scoreboard"),
    ("FUT LIBERTADORES", "https://site.api.espn.com/apis/site/v2/sports/soccer/conmebol.libertadores/scoreboard"),
    ("FUT SUL-AMERICANA", "https://site.api.espn.com/apis/site/v2/sports/soccer/conmebol.sudamericana/scoreboard"),
    ("FUT CHAMPIONS LEAGUE", "https://site.api.espn.com/apis/site/v2/sports/soccer/uefa.champions/scoreboard"),
    ("FUT PREMIER LEAGUE", "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/scoreboard"),
    ("FUT LA LIGA", "https://site.api.espn.com/apis/site/v2/sports/soccer/esp.1/scoreboard"),
    ("FUT ITALIANO", "https://site.api.espn.com/apis/site/v2/sports/soccer/ita.1/scoreboard"),
    ("FUT BUNDESLIGA", "https://site.api.espn.com/apis/site/v2/sports/soccer/ger.1/scoreboard"),
    ("FUT FRANCES", "https://site.api.espn.com/apis/site/v2/sports/soccer/fra.1/scoreboard"),
    ("BAS NBA", "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"),
    ("TEN ATP", "https://site.api.espn.com/apis/site/v2/sports/tennis/atp/scoreboard"),
    ("AUT FORMULA 1", "https://site.api.espn.com/apis/site/v2/sports/racing/f1/scoreboard"),
]


def _parse_ge_agenda_html(html: str, target_date_iso: str, source_url: str) -> List[Dict[str, Any]]:
    """
    Extrai os jogos e transmissões oficiais (liveWatchSources) de window.dataSportsSchedule
    embutido na página oficial https://ge.globo.com/agenda/.
    """
    if not html:
        return []
    found: List[Dict[str, Any]] = []
    idx = html.find("window.dataSportsSchedule")
    if idx < 0:
        return []
    sport_idx = html.find("sport:", idx)
    if sport_idx < 0:
        return []
    brace_idx = html.find("{", sport_idx)
    if brace_idx < 0:
        return []

    try:
        sport_obj, _ = json.JSONDecoder().raw_decode(html, brace_idx)
    except Exception as exc:
        logger.warning(f"Falha ao decodificar window.dataSportsSchedule do ge.globo: {exc}")
        return []

    day_block = sport_obj.get(target_date_iso)
    if not isinstance(day_block, dict):
        return []

    dt_br = datetime.strptime(target_date_iso, "%Y-%m-%d").strftime("%d/%m/%Y")

    for champ_item in day_block.get("championshipsAgenda", []):
        champ_info = champ_item.get("championship") or {}
        champ_name = str(champ_info.get("name") or "").strip()
        champ_url = str(champ_info.get("url") or source_url).strip()

        ev_list = (
            list(champ_item.get("past") or [])
            + list(champ_item.get("now") or [])
            + list(champ_item.get("future") or [])
        )
        for ev in ev_list:
            m = ev.get("match") or {}
            if not isinstance(m, dict):
                continue
            c1 = m.get("firstContestant") or {}
            c2 = m.get("secondContestant") or {}
            home = str(c1.get("popularName") or c1.get("name") or "").strip()
            away = str(c2.get("popularName") or c2.get("name") or "").strip()
            if not home:
                continue

            start_date = str(m.get("startDate") or target_date_iso)
            if start_date and start_date != target_date_iso:
                continue
            start_hour = str(m.get("startHour") or "00:00")[:5]

            # Emissoras oficiais de transmissão (liveWatchSources)
            channels: List[str] = []
            for src in (m.get("liveWatchSources") or []):
                nm = str(src.get("name") or "").strip()
                if not nm or nm.lower() in NON_BROADCASTER_LABELS:
                    continue
                if nm.lower() == "globoplay":
                    # Só inclui Globoplay se nenhum canal linear Globo (Globo/SporTV/Premiere) já estiver presente
                    continue
                if nm not in channels:
                    channels.append(nm)

            # Se sobrou apenas globoplay em liveWatchSources, inclui Globoplay
            if not channels:
                for src in (m.get("liveWatchSources") or []):
                    nm = str(src.get("name") or "").strip()
                    if nm and nm.lower() not in NON_BROADCASTER_LABELS:
                        channels.append(nm)
                        break

            transm_obj = m.get("transmission")
            if not channels and isinstance(transm_obj, dict) and transm_obj.get("name"):
                channels.append(str(transm_obj["name"]).strip())

            if not channels:
                channels = ["ge.globo"]

            ev_url = str((ev.get("editorialData") or {}).get("url") or champ_url or source_url)

            for bc in channels:
                found.append({
                    "DATA": dt_br,
                    "HORA": start_hour,
                    "EMISSORA": bc,
                    "TIME CASA": home,
                    "TIME VISITANTE": away,
                    "CAMPEONATO": champ_name,
                    "raw_title": f"{home} x {away} - {champ_name}".strip(" -"),
                    "source_url": ev_url,
                })

    return found


def collect_globo_epg_events(target_date_iso: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Coleta agenda esportiva oficial Globo / SporTV / Premiere / ge via https://ge.globo.com/agenda/.
    Em modo visual (headless_mode=False), usa Playwright para exibir a navegação ao vivo no Monitor Visual.
    """
    settings = get_all_settings()
    timeout = int(settings.get("request_timeout_sec", 30))
    visual_mode = not bool(settings.get("headless_mode", True))
    agenda_url = "https://ge.globo.com/agenda/"

    events: List[Dict[str, Any]] = []
    warnings: List[str] = []

    if not visual_mode:
        try:
            update_live_api_frame(
                "Globo Agenda Oficial (SSR JSON)", "ge.globo.com/agenda/", agenda_url,
                f"Consultando agenda oficial Globo para {target_date_iso}...",
            )
            sess = build_http_session(timeout_sec=timeout)
            resp = sess.get(agenda_url, timeout=min(timeout, 15))
            if resp.status_code == 200:
                events = _parse_ge_agenda_html(resp.text, target_date_iso, agenda_url)
                update_live_api_frame(
                    "Globo Agenda Oficial (SSR JSON)", "ge.globo.com/agenda/", agenda_url,
                    f"Agenda Globo processada: {len(events)} evento(s) encontrado(s)",
                    http_status=200, items_found=len(events),
                    samples=[f"{e['HORA']} • {e['TIME CASA']} x {e['TIME VISITANTE']} ({e['EMISSORA']})" for e in events[:5]],
                )
        except Exception as exc:
            logger.warning(f"Globo Agenda HTTP direto falhou ({exc}); acionando Playwright...")

    # Modo visual ativo OU HTTP direto não retornou eventos (ex.: data fora da janela SSR) -> Playwright!
    if visual_mode or not events:
        try:
            res = fetch_page_with_playwright(
                agenda_url,
                capture_xhr=True,
                capture_screenshot=visual_mode,
                wait_ms=2200,
            )
            if res["success"]:
                pw_events = _parse_ge_agenda_html(res["html"], target_date_iso, res["final_url"])
                if pw_events:
                    events = pw_events
                elif not events:
                    events = _parse_generic_epg_html(res["html"], target_date_iso, "SporTV", res["final_url"])
            elif res.get("error"):
                warnings.append(f"Globo Agenda Playwright: {res['error']}")
        except Exception as exc:
            warnings.append(f"Globo Agenda erro: {exc}")

    logger.info(f"Globo / SporTV / Premiere Agenda: {len(events)} eventos coletados para {target_date_iso}.")
    return events, warnings


def collect_espn_epg_events(target_date_iso: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Coleta grade esportiva oficial ESPN / Disney+ via JSON APIs oficiais da ESPN."""
    settings = get_all_settings()
    timeout = int(settings.get("request_timeout_sec", 30))
    sess = build_http_session(timeout_sec=timeout)

    date_compact = target_date_iso.replace("-", "")
    events: List[Dict[str, Any]] = []
    warnings: List[str] = []

    update_live_api_frame(
        "ESPN Brasil — API JSON Oficial",
        "espn.com.br (site.api.espn.com)",
        "https://site.api.espn.com/apis/site/v2/sports/...",
        f"Consultando {len(ESPN_SCOREBOARD_FEEDS)} ligas oficiais ESPN para {target_date_iso}...",
        http_status=200, items_found=0, samples=[],
    )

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

                broadcasters: List[str] = []
                for bc in comp_obj.get("broadcasts", []):
                    for nm in bc.get("names", []):
                        if nm and is_valid_brazil_broadcaster(nm) and nm not in broadcasters:
                            broadcasters.append(nm)
                for gbc in comp_obj.get("geoBroadcasts", []):
                    nm = (gbc.get("media") or {}).get("shortName") or ""
                    if nm and is_valid_brazil_broadcaster(nm) and nm not in broadcasters:
                        broadcasters.append(nm)

                if not broadcasters:
                    broadcasters = ["NBA League Pass"] if comp_name == "BAS NBA" else ["Disney+"]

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
                        "source_url": ev_link or "https://www.espn.com.br/",
                    })
            if events:
                update_live_api_frame(
                    "ESPN Brasil — API JSON Oficial",
                    f"ESPN Oficial • {comp_name}",
                    base_url,
                    f"Liga {comp_name} consultada • {len(events)} evento(s) coletado(s)",
                    http_status=200, items_found=len(events),
                    samples=[f"{e['HORA']} • {e['TIME CASA']} x {e['TIME VISITANTE']} ({e['EMISSORA']})" for e in events[-5:]],
                )
        except Exception as exc:
            logger.warning(f"ESPN feed [{comp_name}] erro: {exc}")

    update_live_api_frame(
        "ESPN Brasil — API JSON Oficial",
        "espn.com.br (site.api.espn.com)",
        "https://site.api.espn.com/apis/site/v2/sports/",
        f"Coleta ESPN concluída: {len(events)} evento(s) encontrado(s)",
        http_status=200, items_found=len(events),
        samples=[f"{e['HORA']} • {e['TIME CASA']} x {e['TIME VISITANTE']} ({e['EMISSORA']})" for e in events[:5]],
        active=False,
    )
    logger.info(f"ESPN / Disney+ EPG: {len(events)} eventos coletados para {target_date_iso}.")
    return events, warnings


def _parse_generic_epg_html(html: str, target_date_iso: str, default_broadcaster: str, source_url: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    if not html:
        return found
    dt = datetime.strptime(target_date_iso, "%Y-%m-%d")
    target_date_br = dt.strftime("%d/%m/%Y")
    soup = BeautifulSoup(html, "html.parser")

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
    return found

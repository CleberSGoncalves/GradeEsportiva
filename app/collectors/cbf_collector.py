# app/collectors/cbf_collector.py
"""
Conector 2 (Oficial): CBF / DCO (Confederação Brasileira de Futebol).
Consulta os endpoints oficiais de competições da CBF (Séries A, B, C, D e Copa do Brasil)
em busca das partidas realizadas na data-alvo (D-1) com emissora de transmissão oficial.
Inclui fallback estruturado sobre o HTML oficial da CBF caso algum endpoint mude de formato.
"""
import re
from datetime import datetime
from typing import Dict, Any, List, Tuple

from bs4 import BeautifulSoup

from app.database import get_all_settings
from app.collectors.base import build_http_session
from app.log_manager import get_logger

logger = get_logger("CBFCollector")

CBF_COMPETITIONS = [
    {"slug": "campeonato-brasileiro-serie-a", "name": "FUT BRASILEIRO A"},
    {"slug": "campeonato-brasileiro-serie-b", "name": "FUT BRASILEIRO B"},
    {"slug": "campeonato-brasileiro-serie-c", "name": "FUT BRASILEIRO C"},
    {"slug": "campeonato-brasileiro-serie-d", "name": "FUT BRASILEIRO D"},
    {"slug": "copa-brasil-masculino", "name": "FUT COPA DO BRASIL"},
]


def _extract_matches_from_cbf_json(data: Any, target_date_br: str, target_date_iso: str, comp_name: str, source_url: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []

    def _walk(node: Any):
        if isinstance(node, list):
            for item in node:
                _walk(item)
        elif isinstance(node, dict):
            # Verifica se o dict parece um jogo CBF
            mandante = node.get("mandante") or node.get("time_casa") or node.get("equipe_mandante") or node.get("home")
            visitante = node.get("visitante") or node.get("time_visitante") or node.get("equipe_visitante") or node.get("away")
            if isinstance(mandante, dict):
                mandante = mandante.get("nome") or mandante.get("apelido") or mandante.get("sigla")
            if isinstance(visitante, dict):
                visitante = visitante.get("nome") or visitante.get("apelido") or visitante.get("sigla")

            data_jogo = str(node.get("data") or node.get("data_jogo") or node.get("data_realizacao") or "")
            hora_jogo = str(node.get("hora") or node.get("hora_jogo") or node.get("horario") or "")

            if mandante and visitante and (target_date_br in data_jogo or target_date_iso in data_jogo):
                transm = node.get("transmissao") or node.get("emissora") or node.get("canais") or ""
                if isinstance(transm, list):
                    broadcasters = [str(t.get("nome", t) if isinstance(t, dict) else t).strip() for t in transm if t]
                elif isinstance(transm, dict):
                    broadcasters = [str(transm.get("nome") or "").strip()]
                else:
                    broadcasters = [b.strip() for b in re.split(r"[,/|]", str(transm)) if b.strip()]

                if not broadcasters:
                    broadcasters = ["A Definir"]

                for b in broadcasters:
                    found.append({
                        "DATA": target_date_br,
                        "HORA": hora_jogo[:5] if hora_jogo else "00:00",
                        "EMISSORA": b,
                        "TIME CASA": str(mandante).strip(),
                        "TIME VISITANTE": str(visitante).strip(),
                        "CAMPEONATO": comp_name,
                        "source_url": source_url,
                    })
                return
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)

    _walk(data)
    return found


def _extract_matches_from_cbf_html(html: str, target_date_br: str, comp_name: str, source_url: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select(".partida-desc, .jogo, [class*='match'], [class*='partida'], li")
    for card in cards:
        txt = " ".join(card.get_text(" ", strip=True).split())
        if target_date_br not in txt:
            continue
        m_time = re.search(r"\b(\d{2}:\d{2})\b", txt)
        m_teams = re.search(r"([A-Za-zÀ-ÿ0-9 .'-]{2,40})\s+[xX]\s+([A-Za-zÀ-ÿ0-9 .'-]{2,40})", txt)
        if not m_teams:
            continue
        broadcaster = "A Definir"
        for known in ("SporTV", "Premiere", "Globo", "CazéTV", "Prime Video", "Record", "ESPN", "Disney+"):
            if known.lower() in txt.lower():
                broadcaster = known
                break
        found.append({
            "DATA": target_date_br,
            "HORA": m_time.group(1) if m_time else "00:00",
            "EMISSORA": broadcaster,
            "TIME CASA": m_teams.group(1).strip(),
            "TIME VISITANTE": m_teams.group(2).strip(),
            "CAMPEONATO": comp_name,
            "source_url": source_url,
        })
    return found


def collect_cbf_events(target_date_iso: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    settings = get_all_settings()
    timeout = int(settings.get("request_timeout_sec", 30))
    sess = build_http_session(timeout_sec=timeout)

    dt = datetime.strptime(target_date_iso, "%Y-%m-%d")
    year = dt.year
    target_date_br = dt.strftime("%d/%m/%Y")

    events: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for comp in CBF_COMPETITIONS:
        slug = comp["slug"]
        cname = comp["name"]
        api_urls = [
            f"https://www.cbf.com.br/api/futebol-brasileiro/competicoes/{slug}/{year}/jogos",
            f"https://www.cbf.com.br/futebol-brasileiro/competicoes/{slug}/{year}",
        ]
        comp_collected = False
        for url in api_urls:
            try:
                resp = sess.get(url, timeout=min(timeout, 15))
                if resp.status_code != 200:
                    continue
                ctype = (resp.headers.get("content-type") or "").lower()
                if "json" in ctype:
                    items = _extract_matches_from_cbf_json(resp.json(), target_date_br, target_date_iso, cname, url)
                    events.extend(items)
                    comp_collected = True
                    break
                else:
                    items = _extract_matches_from_cbf_html(resp.text, target_date_br, cname, url)
                    if items:
                        events.extend(items)
                        comp_collected = True
                        break
            except Exception as exc:
                logger.warning(f"CBF [{cname}] endpoint {url} indisponível: {exc}")
        if not comp_collected:
            logger.info(f"CBF [{cname}]: nenhum jogo localizado para {target_date_br} (ou fora de temporada).")

    return events, warnings

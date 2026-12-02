# app/collectors/cbf_collector.py
"""
Conector 2 (Oficial): CBF / DCO (Confederação Brasileira de Futebol).
Calibrado sobre a estrutura oficial atual da CBF:
  - Tabelas oficiais: https://www.cbf.com.br/futebol-brasileiro/tabelas/...
  - API JSON oficial: https://www.cbf.com.br/api/cbf/jogos/campeonato/{id}/rodada/{r}/fase
Intercepta dinamicamente o endpoint /api/cbf/jogos da temporada ativa e consulta as
rodadas adjacentes para localizar todas as partidas da data-alvo (D-1).
"""
import re
from datetime import datetime
from typing import Dict, Any, List, Tuple

from app.database import get_all_settings
from app.collectors.base import build_http_session, fetch_page_with_playwright
from app.log_manager import get_logger

logger = get_logger("CBFCollector")

CBF_TABLE_PAGES = [
    ("FUT BRASILEIRO A", "https://www.cbf.com.br/futebol-brasileiro/tabelas/campeonato-brasileiro/serie-a"),
    ("FUT BRASILEIRO B", "https://www.cbf.com.br/futebol-brasileiro/tabelas/campeonato-brasileiro/serie-b"),
    ("FUT COPA DO BRASIL", "https://www.cbf.com.br/futebol-brasileiro/tabelas/copa-do-brasil"),
]


def _extract_cbf_api_games(data: Any, target_date_br: str, comp_name: str, source_url: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    if not isinstance(data, dict):
        return found

    for grp in data.get("jogos") or []:
        if not isinstance(grp, dict):
            continue
        for j in grp.get("jogo") or []:
            if not isinstance(j, dict):
                continue
            dt_str = str(j.get("data") or "").strip()
            if target_date_br not in dt_str:
                continue
            mandante = (j.get("mandante") or {}).get("nome") if isinstance(j.get("mandante"), dict) else str(j.get("mandante") or "")
            visitante = (j.get("visitante") or {}).get("nome") if isinstance(j.get("visitante"), dict) else str(j.get("visitante") or "")
            hora = str(j.get("hora") or "00:00").strip()[:5]
            if not mandante:
                continue

            transm = j.get("transmissao") or j.get("emissora") or j.get("canais") or ""
            if isinstance(transm, list):
                broadcasters = [str(t.get("nome", t) if isinstance(t, dict) else t).strip() for t in transm if t]
            elif isinstance(transm, dict) and transm.get("nome"):
                broadcasters = [str(transm["nome"]).strip()]
            else:
                broadcasters = [b.strip() for b in re.split(r"[,/|]", str(transm)) if b.strip()]
            if not broadcasters:
                broadcasters = ["CBF Oficial"]

            for bc in broadcasters:
                found.append({
                    "DATA": target_date_br,
                    "HORA": hora,
                    "EMISSORA": bc,
                    "TIME CASA": str(mandante).strip(),
                    "TIME VISITANTE": str(visitante).strip(),
                    "CAMPEONATO": comp_name,
                    "raw_title": f"{mandante} x {visitante} - {comp_name}",
                    "source_url": source_url,
                })
    return found


def collect_cbf_events(target_date_iso: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    settings = get_all_settings()
    timeout = int(settings.get("request_timeout_sec", 30))
    visual_mode = not bool(settings.get("headless_mode", True))
    sess = build_http_session(timeout_sec=timeout)

    dt = datetime.strptime(target_date_iso, "%Y-%m-%d")
    target_date_br = dt.strftime("%d/%m/%Y")

    events: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for comp_name, page_url in CBF_TABLE_PAGES:
        try:
            pw = fetch_page_with_playwright(
                page_url,
                capture_xhr=True,
                capture_screenshot=visual_mode,
                wait_ms=2000,
                timeout_sec=min(timeout, 25),
            )
            if not pw["success"]:
                continue

            # Localiza a chamada /api/cbf/jogos/campeonato/{id}/rodada/{r}/fase interceptada
            jogos_xhr = [x for x in pw.get("xhr_json", []) if "/api/cbf/jogos/" in x.get("url", "")]
            for x in jogos_xhr:
                xurl = x["url"]
                items = _extract_cbf_api_games(x.get("data"), target_date_br, comp_name, page_url)
                events.extend(items)

                # Verifica também rodada anterior e seguinte (caso target_date esteja na fronteira de rodadas)
                m_rod = re.search(r"(/api/cbf/jogos/campeonato/\d+/rodada/)(\d+)(/fase)", xurl)
                if m_rod and not items:
                    cur_r = int(m_rod.group(2))
                    for delta in (-1, 1):
                        nr = cur_r + delta
                        if nr < 1:
                            continue
                        adj_url = f"https://www.cbf.com.br{m_rod.group(1)}{nr}{m_rod.group(3)}"
                        try:
                            r_adj = sess.get(adj_url, timeout=10)
                            if r_adj.status_code == 200:
                                adj_items = _extract_cbf_api_games(r_adj.json(), target_date_br, comp_name, page_url)
                                if adj_items:
                                    events.extend(adj_items)
                                    break
                        except Exception:
                            pass
        except Exception as exc:
            warnings.append(f"CBF [{comp_name}]: {exc}")
            logger.warning(f"CBF [{comp_name}] erro: {exc}")

    logger.info(f"CBF / DCO Oficial: {len(events)} eventos coletados para {target_date_br}.")
    return events, warnings

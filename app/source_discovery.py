# app/source_discovery.py
"""
Radar Inteligente de Descoberta de Novas Fontes (Oficiais & Alternativas).
Executado automaticamente todo dia às 10:00 BRT (APScheduler) ou sob demanda pelo botão
na aba Fontes & Site Learner.

Como funciona:
  1. Motor YouTube (API v3): verifica novos canais esportivos brasileiros oficiais e alternativos
     com transmissões reais (ex.: TNT Sports, Desimpedidos, Paulistão, Copa Truck, Porsche Cup, NSports).
  2. Motor Feeds & Portais Web (Oficiais + Alternativos): valida conectividade real e executa
     o Site Learner sobre feeds JSON esportivos adicionais e portais alternativos de grade ("Onde Assistir").
  3. Governança (Human-in-the-Loop): salva candidatos validados em 'discovered_sources' com
     status='pending', confiança e prévia real dos eventos. O usuário escolhe aprovar como
     Fonte Alternativa (ou Oficial) em 1 clique — ou descartar para não sugerir novamente.
"""
import re
import json
import threading
from datetime import datetime
from typing import Dict, Any, List, Optional
from urllib.parse import urlparse

from app.database import get_conn, record_event_audit
from app.collectors.base import build_http_session
from app.collectors.youtube_collector import get_youtube_api_key, YT_CHANNELS_URL, YT_PLAYLIST_ITEMS_URL
from app.site_learner import learn_site
from app.log_manager import get_logger

logger = get_logger("SourceDiscovery")

_DISC_LOCK = threading.Lock()
_DISCOVERY_STATE: Dict[str, Any] = {
    "running": False,
    "started_at": "",
    "finished_at": "",
    "triggered_by": "",
    "current_step": "",
    "checked": 0,
    "total": 0,
    "new_found": 0,
    "last_summary": "",
}

# Pool curado de canais YouTube esportivos brasileiros (Oficiais e Alternativos)
YOUTUBE_DISCOVERY_CANDIDATES: List[Dict[str, Any]] = [
    {
        "slug_key": "yt_tnt_sports_br",
        "handle": "@TNTSportsBR",
        "name": "TNT Sports Brasil",
        "broadcaster": "TNT Sports",
        "default_prefix": "FUT",
        "category": "official",
        "reason": "Canal oficial da TNT Sports Brasil (Champions League, Paulistão e programas ao vivo).",
    },
    {
        "slug_key": "yt_desimpedidos_ec",
        "handle": "@DesimpedidosEsporteClube",
        "name": "Desimpedidos Esporte Clube",
        "broadcaster": "YouTube Desimpedidos",
        "default_prefix": "FUT",
        "category": "alternative",
        "reason": "Canal esportivo alternativo com transmissões oficiais de futebol (Série B, Paulistão, Copinha).",
    },
    {
        "slug_key": "yt_paulistao",
        "handle": "@paulistao",
        "name": "Paulistão Oficial (FPF)",
        "broadcaster": "YouTube Paulistão",
        "default_prefix": "FUT",
        "category": "official",
        "reason": "Canal oficial da Federação Paulista de Futebol com transmissões ao vivo.",
    },
    {
        "slug_key": "yt_copa_truck",
        "handle": "@CopaTruckOficial",
        "name": "Copa Truck Oficial",
        "broadcaster": "YouTube Copa Truck",
        "default_prefix": "AUT",
        "category": "official",
        "reason": "Canal oficial da Copa Truck com corridas e classificações ao vivo (AUT).",
    },
    {
        "slug_key": "yt_porsche_cup",
        "handle": "@PorscheCupBrasil",
        "name": "Porsche Cup Brasil",
        "broadcaster": "YouTube Porsche Cup",
        "default_prefix": "AUT",
        "category": "official",
        "reason": "Canal oficial da Porsche Cup Brasil com etapas ao vivo (AUT).",
    },
    {
        "slug_key": "yt_nsports",
        "handle": "@NSportsOficial",
        "name": "NSports Oficial",
        "broadcaster": "NSports",
        "default_prefix": "VOL",
        "category": "alternative",
        "reason": "Plataforma esportiva com transmissões de futsal, basquete, vôlei e automobilismo.",
    },
    {
        "slug_key": "yt_bandsports",
        "handle": "@BandSports",
        "name": "BandSports Oficial",
        "broadcaster": "BandSports",
        "default_prefix": "AUT",
        "category": "official",
        "reason": "Canal oficial BandSports (Fórmula 1, tênis, basquete e automobilismo).",
    },
    {
        "slug_key": "yt_wsl",
        "handle": "@wsl",
        "name": "World Surf League (WSL)",
        "broadcaster": "YouTube WSL",
        "default_prefix": "SRF",
        "category": "official",
        "reason": "Canal oficial da WSL com baterias ao vivo do Championship Tour e Challenger Series (SRF).",
    },
]

# Pool curado de fontes Web / JSON APIs (Oficiais complementares e Portais Alternativos)
WEB_DISCOVERY_CANDIDATES: List[Dict[str, Any]] = [
    {
        "slug_key": "web_espn_paulista",
        "name": "ESPN Feed — Campeonato Paulista (FUT)",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.camp.paulista/scoreboard?lang=pt&region=br",
        "default_broadcaster": "TNT",
        "default_prefix": "FUT",
        "category": "official",
        "reason": "Feed JSON oficial da ESPN cobrindo jogos e emissoras do Campeonato Paulista.",
        "recipe_override": {
            "strategy": "json_api",
            "endpoint": "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.camp.paulista/scoreboard?dates={YYYYMMDD}&lang=pt&region=br",
            "item_path": "events",
            "field_mapping": {
                "DATA": "date",
                "HORA": "date",
                "TITLE": "name",
                "TIME CASA": "competitions.0.competitors.0.team.displayName",
                "TIME VISITANTE": "competitions.0.competitors.1.team.displayName",
                "EMISSORA": "competitions.0.broadcasts.0.names",
                "CAMPEONATO": "const:FUT PAULISTA",
                "URL": "links.0.href",
            },
            "default_broadcaster": "TNT",
            "default_prefix": "FUT",
            "use_playwright": False,
        },
    },
    {
        "slug_key": "web_espn_carioca",
        "name": "ESPN Feed — Campeonato Carioca (FUT)",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.camp.carioca/scoreboard?lang=pt&region=br",
        "default_broadcaster": "BandSports",
        "default_prefix": "FUT",
        "category": "official",
        "reason": "Feed JSON oficial da ESPN cobrindo partidas do Campeonato Carioca.",
        "recipe_override": {
            "strategy": "json_api",
            "endpoint": "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.camp.carioca/scoreboard?dates={YYYYMMDD}&lang=pt&region=br",
            "item_path": "events",
            "field_mapping": {
                "DATA": "date",
                "HORA": "date",
                "TITLE": "name",
                "TIME CASA": "competitions.0.competitors.0.team.displayName",
                "TIME VISITANTE": "competitions.0.competitors.1.team.displayName",
                "EMISSORA": "competitions.0.broadcasts.0.names",
                "CAMPEONATO": "const:FUT CARIOCA",
                "URL": "links.0.href",
            },
            "default_broadcaster": "BandSports",
            "default_prefix": "FUT",
            "use_playwright": False,
        },
    },
    {
        "slug_key": "web_espn_wta",
        "name": "ESPN Feed — Tênis WTA (TEN)",
        "url": "https://site.api.espn.com/apis/site/v2/sports/tennis/wta/scoreboard?lang=pt&region=br",
        "default_broadcaster": "ESPN",
        "default_prefix": "TEN",
        "category": "official",
        "reason": "Feed JSON oficial de torneios de Tênis feminino WTA com transmissão ESPN/Disney+.",
        "recipe_override": {
            "strategy": "json_api",
            "endpoint": "https://site.api.espn.com/apis/site/v2/sports/tennis/wta/scoreboard?dates={YYYYMMDD}&lang=pt&region=br",
            "item_path": "events",
            "field_mapping": {
                "DATA": "date",
                "HORA": "date",
                "TITLE": "name",
                "CAMPEONATO": "const:TEN WTA",
                "URL": "links.0.href",
            },
            "default_broadcaster": "Disney+",
            "default_prefix": "TEN",
            "use_playwright": False,
        },
    },
    {
        "slug_key": "web_espn_nfl",
        "name": "ESPN Feed — Futebol Americano NFL",
        "url": "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?lang=pt&region=br",
        "default_broadcaster": "ESPN",
        "default_prefix": "FUT",
        "category": "alternative",
        "reason": "Feed JSON alternativo de transmissões da NFL na ESPN / Disney+ / CazéTV.",
        "recipe_override": {
            "strategy": "json_api",
            "endpoint": "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates={YYYYMMDD}&lang=pt&region=br",
            "item_path": "events",
            "field_mapping": {
                "DATA": "date",
                "HORA": "date",
                "TITLE": "name",
                "TIME CASA": "competitions.0.competitors.0.team.displayName",
                "TIME VISITANTE": "competitions.0.competitors.1.team.displayName",
                "EMISSORA": "competitions.0.broadcasts.0.names",
                "CAMPEONATO": "const:FUT NFL",
                "URL": "links.0.href",
            },
            "default_broadcaster": "ESPN",
            "default_prefix": "FUT",
            "use_playwright": False,
        },
    },
    {
        "slug_key": "web_uol_jogos_hoje",
        "name": "UOL Esporte — Guia Jogos de Hoje",
        "url": "https://www.uol.com.br/esporte/futebol/central-de-jogos/",
        "default_broadcaster": "",
        "default_prefix": "FUT",
        "category": "alternative",
        "reason": "Portal esportivo alternativo consolidado no Brasil listando horários e canais de transmissão.",
    },
    {
        "slug_key": "web_lance_onde_assistir",
        "name": "Lance! — Programação & Onde Assistir",
        "url": "https://www.lance.com.br/mais-esportes",
        "default_broadcaster": "",
        "default_prefix": "",
        "category": "alternative",
        "reason": "Portal alternativo com agenda de futebol, vôlei, basquete, tênis e automobilismo.",
    },
    {
        "slug_key": "web_otd_agenda",
        "name": "Olimpíada Todo Dia (OTD) — Agenda Esportiva",
        "url": "https://www.olimpiadatododia.com.br/agenda-do-dia/",
        "default_broadcaster": "SporTV",
        "default_prefix": "VOL",
        "category": "alternative",
        "reason": "Excelente fonte alternativa para modalidades olímpicas: Vôlei, Vôlei de Praia, Skate, Surfe e Tênis de Mesa.",
    },
]


def get_discovery_status() -> Dict[str, Any]:
    with _DISC_LOCK:
        st = dict(_DISCOVERY_STATE)
    with get_conn() as conn:
        pending_cnt = conn.execute("SELECT COUNT(*) FROM discovered_sources WHERE status = 'pending'").fetchone()[0]
    st["pending_count"] = int(pending_cnt)
    return st


def list_discovered_sources(status_filter: str = "pending") -> Dict[str, Any]:
    with get_conn() as conn:
        if status_filter and status_filter.lower() != "all":
            rows = conn.execute(
                "SELECT * FROM discovered_sources WHERE status = ? ORDER BY confidence DESC, id DESC",
                (status_filter.lower(),),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM discovered_sources ORDER BY status ASC, confidence DESC, id DESC").fetchall()

        counts = {
            "pending": conn.execute("SELECT COUNT(*) FROM discovered_sources WHERE status = 'pending'").fetchone()[0],
            "approved": conn.execute("SELECT COUNT(*) FROM discovered_sources WHERE status = 'approved'").fetchone()[0],
            "rejected": conn.execute("SELECT COUNT(*) FROM discovered_sources WHERE status = 'rejected'").fetchone()[0],
        }

    items = []
    for r in rows:
        d = dict(r)
        try:
            d["recipe"] = json.loads(d.get("recipe_json") or "{}")
        except Exception:
            d["recipe"] = {}
        try:
            d["sample_events"] = json.loads(d.get("sample_events_json") or "[]")
        except Exception:
            d["sample_events"] = []
        items.append(d)

    return {"items": items, "counts": counts}


def _existing_keys() -> Dict[str, set]:
    with get_conn() as conn:
        src_urls = {str(r[0]).rstrip("/").lower() for r in conn.execute("SELECT url FROM sources").fetchall()}
        yt_ids = {str(r[0]).strip() for r in conn.execute("SELECT channel_id FROM youtube_channels").fetchall()}
        disc_slugs = {str(r[0]).strip() for r in conn.execute("SELECT slug_key FROM discovered_sources").fetchall()}
        disc_urls = {str(r[0]).rstrip("/").lower() for r in conn.execute("SELECT url FROM discovered_sources").fetchall()}
    return {"src_urls": src_urls, "yt_ids": yt_ids, "disc_slugs": disc_slugs, "disc_urls": disc_urls}


def _save_candidate(cand: Dict[str, Any]) -> bool:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT OR IGNORE INTO discovered_sources
               (slug_key, name, url, channel_id, category, discovery_kind,
                default_broadcaster, default_prefix, strategy, recipe_json,
                confidence, sample_events_count, sample_events_json, reason, status, discovered_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
            (
                cand["slug_key"], cand["name"], cand["url"], cand.get("channel_id", ""),
                cand.get("category", "alternative"), cand.get("discovery_kind", "web_site"),
                cand.get("default_broadcaster", ""), cand.get("default_prefix", ""),
                cand.get("strategy", ""), json.dumps(cand.get("recipe") or {}, ensure_ascii=False),
                int(cand.get("confidence", 60)), int(cand.get("sample_events_count", 0)),
                json.dumps(cand.get("sample_events") or [], ensure_ascii=False),
                cand.get("reason", ""), now,
            ),
        )
        return cur.rowcount > 0


def _probe_youtube_candidates(existing: Dict[str, set], max_items: int = 4) -> int:
    api_key = get_youtube_api_key()
    if not api_key:
        return 0
    sess = build_http_session(timeout_sec=12)
    added = 0

    for cand in YOUTUBE_DISCOVERY_CANDIDATES:
        if added >= max_items:
            break
        if cand["slug_key"] in existing["disc_slugs"]:
            continue

        with _DISC_LOCK:
            _DISCOVERY_STATE["current_step"] = f"Verificando canal YouTube: {cand['name']}..."
            _DISCOVERY_STATE["checked"] += 1

        try:
            r = sess.get(
                YT_CHANNELS_URL,
                params={"part": "snippet,statistics", "forHandle": cand["handle"], "key": api_key},
                timeout=10,
            )
            if r.status_code != 200:
                continue
            items = r.json().get("items", [])
            if not items:
                continue
            ch = items[0]
            cid = ch["id"]
            if cid in existing["yt_ids"]:
                continue

            ch_title = (ch.get("snippet") or {}).get("title") or cand["name"]
            subs = int((ch.get("statistics") or {}).get("subscriberCount") or 0)

            # Amostra rápida (1 unidade de cota) dos últimos vídeos do canal para comprovar atividade real
            sample_evs = []
            if cid.startswith("UC"):
                r_pl = sess.get(
                    YT_PLAYLIST_ITEMS_URL,
                    params={"part": "snippet", "playlistId": "UU" + cid[2:], "maxResults": 5, "key": api_key},
                    timeout=10,
                )
                if r_pl.status_code == 200:
                    for v in r_pl.json().get("items", []):
                        sn = v.get("snippet") or {}
                        sample_evs.append({
                            "DATA": str(sn.get("publishedAt") or "")[:10],
                            "EMISSORA": cand["broadcaster"],
                            "HORA": str(sn.get("publishedAt") or "")[11:16],
                            "TIME CASA": str(sn.get("title") or "")[:90],
                            "TIME VISITANTE": "",
                            "CAMPEONATO": cand["default_prefix"] or "FUT",
                        })

            ok = _save_candidate({
                "slug_key": cand["slug_key"],
                "name": f"{ch_title} (YouTube)",
                "url": f"https://www.youtube.com/{cand['handle']}",
                "channel_id": cid,
                "category": cand["category"],
                "discovery_kind": "youtube_channel",
                "default_broadcaster": cand["broadcaster"],
                "default_prefix": cand["default_prefix"],
                "strategy": "youtube_api",
                "recipe": {"channel_id": cid, "handle": cand["handle"]},
                "confidence": 92 if subs >= 50000 else 78,
                "sample_events_count": len(sample_evs),
                "sample_events": sample_evs[:5],
                "reason": f"{cand['reason']} ({subs:,} inscritos verificados na API YouTube).".replace(",", "."),
            })
            if ok:
                added += 1
                existing["disc_slugs"].add(cand["slug_key"])
                with _DISC_LOCK:
                    _DISCOVERY_STATE["new_found"] += 1
        except Exception as exc:
            logger.warning(f"Radar YouTube falhou para {cand['name']}: {exc}")

    return added


def _probe_web_candidates(existing: Dict[str, set], candidates: List[Dict[str, Any]], max_items: int = 4) -> int:
    sess = build_http_session(timeout_sec=12)
    added = 0

    for cand in candidates:
        if added >= max_items:
            break
        norm_url = str(cand["url"]).rstrip("/").lower()
        if cand["slug_key"] in existing["disc_slugs"] or norm_url in existing["src_urls"] or norm_url in existing["disc_urls"]:
            continue

        with _DISC_LOCK:
            _DISCOVERY_STATE["current_step"] = f"Validando fonte web: {cand['name']}..."
            _DISCOVERY_STATE["checked"] += 1

        try:
            # 1. Se o candidato já possui receita JSON estruturada conhecida, valida conectividade HTTP real!
            if cand.get("recipe_override"):
                resp = sess.get(cand["url"], timeout=10)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                raw_evs = data.get("events", []) if isinstance(data, dict) else []
                sample_evs = []
                for ev in raw_evs[:5]:
                    sample_evs.append({
                        "DATA": str(ev.get("date") or "")[:10],
                        "EMISSORA": cand.get("default_broadcaster") or "ESPN",
                        "HORA": str(ev.get("date") or "")[11:16],
                        "TIME CASA": str(ev.get("shortName") or ev.get("name") or "")[:80],
                        "TIME VISITANTE": "",
                        "CAMPEONATO": cand.get("default_prefix") or "FUT",
                    })
                ok = _save_candidate({
                    "slug_key": cand["slug_key"],
                    "name": cand["name"],
                    "url": cand["url"],
                    "category": cand.get("category", "official"),
                    "discovery_kind": "web_site",
                    "default_broadcaster": cand.get("default_broadcaster", ""),
                    "default_prefix": cand.get("default_prefix", ""),
                    "strategy": "json_api",
                    "recipe": cand["recipe_override"],
                    "confidence": 94 if sample_evs else 84,
                    "sample_events_count": len(sample_evs),
                    "sample_events": sample_evs,
                    "reason": f"{cand['reason']} (Endpoint JSON oficial respondeu HTTP 200).",
                })
                if ok:
                    added += 1
                    existing["disc_slugs"].add(cand["slug_key"])
                    with _DISC_LOCK:
                        _DISCOVERY_STATE["new_found"] += 1
                continue

            # 2. Para sites HTML/alternativos, usa o Site Learner real para testar extração!
            res = learn_site(
                url=cand["url"],
                user_instruction=cand.get("reason") or "Coletar agenda de eventos esportivos com data, horário, equipes e emissora.",
                default_broadcaster=cand.get("default_broadcaster", ""),
                default_prefix=cand.get("default_prefix", ""),
                force_visible=False,
                operator="source_discovery",
            )
            if res.get("success") and res.get("total_extracted", 0) > 0:
                ok = _save_candidate({
                    "slug_key": cand["slug_key"],
                    "name": cand["name"],
                    "url": cand["url"],
                    "category": cand.get("category", "alternative"),
                    "discovery_kind": "web_site",
                    "default_broadcaster": cand.get("default_broadcaster", ""),
                    "default_prefix": cand.get("default_prefix", ""),
                    "strategy": (res.get("recipe") or {}).get("strategy", "html_selectors"),
                    "recipe": res.get("recipe") or {},
                    "confidence": int(res.get("confidence", 70)),
                    "sample_events_count": int(res.get("total_extracted", 0)),
                    "sample_events": (res.get("preview_events") or [])[:6],
                    "reason": f"{cand['reason']} ({res.get('strategy_label', 'Extraído')} — {res.get('total_extracted')} eventos na prévia).",
                })
                if ok:
                    added += 1
                    existing["disc_slugs"].add(cand["slug_key"])
                    with _DISC_LOCK:
                        _DISCOVERY_STATE["new_found"] += 1
        except Exception as exc:
            logger.warning(f"Radar Web falhou para {cand['name']}: {exc}")

    return added


def run_source_discovery_sync(
    triggered_by: str = "scheduler_10h",
    focus_query: str = "",
    custom_candidates: Optional[List[Dict[str, Any]]] = None,
    max_per_motor: int = 3,
) -> Dict[str, Any]:
    """
    Executa a varredura de descoberta de novas fontes (Oficiais e Alternativas),
    testando cada candidato de verdade antes de colocá-lo na fila de aprovação.
    """
    with _DISC_LOCK:
        if _DISCOVERY_STATE["running"]:
            return dict(_DISCOVERY_STATE)
        _DISCOVERY_STATE.update({
            "running": True,
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": "",
            "triggered_by": triggered_by,
            "current_step": "Iniciando Radar de Descoberta de Fontes...",
            "checked": 0,
            "total": len(custom_candidates) if custom_candidates is not None else (max_per_motor * 2),
            "new_found": 0,
            "last_summary": "",
        })

    logger.info(f"Radar de Descoberta iniciado por {triggered_by} (foco='{focus_query or 'geral'}').")
    existing = _existing_keys()
    added_total = 0

    try:
        if custom_candidates is not None:
            added_total += _probe_web_candidates(existing, custom_candidates, max_items=len(custom_candidates))
        else:
            web_pool = list(WEB_DISCOVERY_CANDIDATES)
            if focus_query.strip():
                q = focus_query.strip().lower()
                prioritized = [c for c in web_pool if q in (c["name"] + " " + c["reason"] + " " + c["default_prefix"]).lower()]
                others = [c for c in web_pool if c not in prioritized]
                web_pool = prioritized + others

            added_total += _probe_youtube_candidates(existing, max_items=max_per_motor)
            added_total += _probe_web_candidates(existing, web_pool, max_items=max_per_motor)
    finally:
        finished = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        summary = f"Radar concluído: {added_total} nova(s) fonte(s) validada(s) aguardando autorização."
        with _DISC_LOCK:
            _DISCOVERY_STATE.update({
                "running": False,
                "finished_at": finished,
                "current_step": "Concluído",
                "last_summary": summary,
            })
        logger.info(summary)

    return get_discovery_status()


def start_source_discovery_async(triggered_by: str = "manual", focus_query: str = "") -> Dict[str, Any]:
    with _DISC_LOCK:
        if _DISCOVERY_STATE["running"]:
            return dict(_DISCOVERY_STATE)
    th = threading.Thread(
        target=run_source_discovery_sync,
        kwargs={"triggered_by": triggered_by, "focus_query": focus_query},
        daemon=True,
    )
    th.start()
    return {"running": True, "triggered_by": triggered_by}


def approve_discovered_source(disc_id: int, as_official: bool = False, actor: str = "admin") -> Dict[str, Any]:
    """
    Aprova uma fonte descoberta e integra imediatamente ao motor de coleta:
      - youtube_channel -> tabela youtube_channels (ativa)
      - web_site        -> tabela sources (ativa, marcada como Oficial ou Alternativa)
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM discovered_sources WHERE id = ?", (disc_id,)).fetchone()
        if not row:
            raise ValueError("Fonte sugerida não encontrada.")
        d = dict(row)

        if d["discovery_kind"] == "youtube_channel" and d.get("channel_id"):
            conn.execute(
                """INSERT OR IGNORE INTO youtube_channels
                   (channel_id, name, broadcaster, default_prefix, is_active, created_at)
                   VALUES (?, ?, ?, ?, 1, ?)""",
                (d["channel_id"], d["name"].replace(" (YouTube)", ""), d["default_broadcaster"] or d["name"], d["default_prefix"], now),
            )
            created_kind = "youtube_channel"
            created_id = None
        else:
            slug_base = re.sub(r"[^a-z0-9]+", "_", d["name"].lower()).strip("_") or "fonte_alt"
            prefix_tag = "official" if as_official else "alt"
            slug = f"{prefix_tag}_{slug_base}"
            suf = 1
            while conn.execute("SELECT id FROM sources WHERE slug = ?", (slug,)).fetchone():
                suf += 1
                slug = f"{prefix_tag}_{slug_base}_{suf}"

            cur = conn.execute(
                """INSERT INTO sources
                   (slug, name, source_type, url, default_broadcaster, default_prefix,
                    description, user_instruction, recipe_json, is_official, is_builtin,
                    is_active, last_status, created_at, updated_at)
                   VALUES (?, ?, 'learned_recipe', ?, ?, ?, ?, ?, ?, ?, 0, 1, 'ok', ?, ?)""",
                (
                    slug, d["name"], d["url"], d["default_broadcaster"], d["default_prefix"],
                    d["reason"], f"Aprovada via Radar de Descoberta ({'Oficial' if as_official else 'Alternativa'})",
                    d["recipe_json"] or "{}", 1 if as_official else 0, now, now,
                ),
            )
            created_kind = "source"
            created_id = cur.lastrowid

        conn.execute(
            "UPDATE discovered_sources SET status = 'approved', category = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?",
            ("official" if as_official else "alternative", actor, now, disc_id),
        )
        record_event_audit(
            conn, None, "approve_source", actor,
            f"Fonte '{d['name']}' autorizada como {'Oficial' if as_official else 'Alternativa'} via Radar de Descoberta.",
            {"discovered_id": disc_id}, {"kind": created_kind, "source_id": created_id, "as_official": as_official},
        )

    logger.info(f"Fonte descoberta '{d['name']}' autorizada por {actor} como {'Oficial' if as_official else 'Alternativa'}.")
    return {"success": True, "kind": created_kind, "source_id": created_id, "name": d["name"]}


def reject_discovered_source(disc_id: int, actor: str = "admin") -> bool:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE discovered_sources SET status = 'rejected', reviewed_by = ?, reviewed_at = ? WHERE id = ?",
            (actor, now, disc_id),
        )
        return cur.rowcount > 0

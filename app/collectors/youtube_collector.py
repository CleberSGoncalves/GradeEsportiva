# app/collectors/youtube_collector.py
"""
Conector 1 (Oficial): YouTube Data API v3.
Coleta transmissões encerradas (eventType=completed) nos canais oficiais cadastrados
(CazéTV, Canal GOAT, LNF TV, NBB Oficial e novos canais adicionados na UI),
convertendo a janela de data D-1 do Horário de Brasília (UTC-3) para UTC
e recuperando o horário oficial de início via videos.list (liveStreamingDetails.actualStartTime).
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Tuple

from app.config import TIMEZONE_NAME
from app.database import get_conn, get_secret, set_secret, get_all_settings
from app.collectors.base import build_http_session
from app.log_manager import get_logger

logger = get_logger("YouTubeCollector")
BRT = ZoneInfo(TIMEZONE_NAME)
UTC = ZoneInfo("UTC")

YT_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
YT_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
YT_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"


def get_youtube_api_key() -> str:
    return get_secret("youtube_api_key", env_var="YOUTUBE_API_KEY")


def set_youtube_api_key(key: str) -> None:
    set_secret("youtube_api_key", key)


def test_youtube_api_key(api_key_override: str = "") -> Dict[str, Any]:
    key = (api_key_override or "").strip()
    if not key or key.startswith("****"):
        key = get_youtube_api_key()
    if not key:
        return {"success": False, "error": "Chave YouTube Data API v3 não informada."}

    sess = build_http_session()
    try:
        resp = sess.get(
            YT_CHANNELS_URL,
            params={"part": "snippet", "id": "UC4j1m_vL4qG_qfUu_5iRk4A", "key": key},
            timeout=15,
        )
        if resp.status_code == 200:
            items = resp.json().get("items", [])
            ch_title = items[0]["snippet"]["title"] if items else "YouTube Data API v3"
            return {"success": True, "message": f"Chave YouTube API v3 válida! Canal de teste verificado: {ch_title}."}
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        err_msg = data.get("error", {}).get("message") or f"HTTP {resp.status_code}"
        return {"success": False, "error": f"Falha na chave YouTube: {err_msg}"}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def list_active_channels() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM youtube_channels WHERE is_active = 1 ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]


def collect_youtube_events(target_date_iso: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Coleta eventos transmitidos no dia target_date_iso (YYYY-MM-DD, Horário de Brasília).
    Retorna (lista_eventos_brutos, lista_avisos_ou_erros).
    """
    api_key = get_youtube_api_key()
    if not api_key:
        msg = "Chave YouTube Data API v3 não configurada em Configurações > APIs. Conector YouTube pulado."
        logger.warning(msg)
        return [], [msg]

    channels = list_active_channels()
    if not channels:
        return [], ["Nenhum canal YouTube oficial ativo cadastrado."]

    settings = get_all_settings()
    timeout = int(settings.get("request_timeout_sec", 30))
    sess = build_http_session(timeout_sec=timeout)

    # Janela de 24h no fuso de Brasília convertida para UTC
    day_start_brt = datetime.strptime(target_date_iso, "%Y-%m-%d").replace(tzinfo=BRT)
    day_end_brt = day_start_brt + timedelta(days=1) - timedelta(seconds=1)
    # Margem de +/- 6h na busca porque publishedAfter usa data de criação da live, filtramos pelo actualStartTime depois
    search_start_utc = (day_start_brt - timedelta(hours=6)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    search_end_utc = (day_end_brt + timedelta(hours=6)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    events: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for ch in channels:
        cid = ch["channel_id"]
        cname = ch["name"]
        broadcaster = ch["broadcaster"] or cname
        default_prefix = ch.get("default_prefix") or ""

        try:
            resp = sess.get(
                YT_SEARCH_URL,
                params={
                    "part": "snippet",
                    "channelId": cid,
                    "type": "video",
                    "eventType": "completed",
                    "order": "date",
                    "maxResults": 25,
                    "publishedAfter": search_start_utc,
                    "publishedBefore": search_end_utc,
                    "key": api_key,
                },
                timeout=timeout,
            )
            if resp.status_code != 200:
                err_txt = resp.text[:220]
                warnings.append(f"YouTube [{cname}]: HTTP {resp.status_code} ({err_txt})")
                logger.warning(f"YouTube API falhou para {cname} ({cid}): HTTP {resp.status_code}")
                continue

            items = resp.json().get("items", [])
            video_ids = [it["id"]["videoId"] for it in items if it.get("id", {}).get("videoId")]
            if not video_ids:
                logger.info(f"YouTube [{cname}]: nenhuma transmissão concluída na janela de {target_date_iso}.")
                continue

            # Consulta detalhes de horário real de início (liveStreamingDetails)
            vresp = sess.get(
                YT_VIDEOS_URL,
                params={
                    "part": "snippet,liveStreamingDetails",
                    "id": ",".join(video_ids[:50]),
                    "key": api_key,
                },
                timeout=timeout,
            )
            vitems = vresp.json().get("items", []) if vresp.status_code == 200 else []
            vmap = {v["id"]: v for v in vitems}

            for vid in video_ids:
                vdata = vmap.get(vid)
                if not vdata:
                    continue
                snippet = vdata.get("snippet", {})
                live_info = vdata.get("liveStreamingDetails", {})
                start_iso = (
                    live_info.get("actualStartTime")
                    or live_info.get("scheduledStartTime")
                    or snippet.get("publishedAt")
                    or ""
                )
                if not start_iso:
                    continue
                try:
                    dt_brt = datetime.fromisoformat(start_iso.replace("Z", "+00:00")).astimezone(BRT)
                except Exception:
                    continue

                if dt_brt.strftime("%Y-%m-%d") != target_date_iso:
                    continue

                title = snippet.get("title", "").strip()
                events.append({
                    "DATA": dt_brt.strftime("%d/%m/%Y"),
                    "HORA": dt_brt.strftime("%H:%M"),
                    "EMISSORA": broadcaster,
                    "raw_title": title,
                    "CAMPEONATO": "",
                    "default_prefix": default_prefix,
                    "source_url": f"https://www.youtube.com/watch?v={vid}",
                })

            logger.info(f"YouTube [{cname}]: {len(video_ids)} vídeos avaliados para {target_date_iso}.")
        except Exception as exc:
            warnings.append(f"YouTube [{cname}]: {exc}")
            logger.error(f"Erro ao coletar canal YouTube {cname}: {exc}")

    return events, warnings

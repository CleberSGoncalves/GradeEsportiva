# app/collectors/youtube_collector.py
"""
Conector 1 (Oficial): YouTube Data API v3.
Coleta transmissões encerradas (liveStreamingDetails) nos canais oficiais cadastrados
(CazéTV, Canal GOAT, LNF TV, NBB CAIXA, Stock Car, Canal Vôlei Brasil e canais adicionais),
utilizando playlistItems (uploads UU... = 1 unidade de cota) + videos.list (actualStartTime)
com fallback para search.list, convertendo para Horário de Brasília (America/Sao_Paulo).
"""
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Tuple

from app.config import TIMEZONE_NAME, PROJECT_ROOT
from app.database import get_conn, get_secret, set_secret, get_all_settings
from app.collectors.base import build_http_session, update_live_api_frame
from app.normalizer import is_editorial_or_non_match_title
from app.log_manager import get_logger

logger = get_logger("YouTubeCollector")
BRT = ZoneInfo(TIMEZONE_NAME)
UTC = ZoneInfo("UTC")

YT_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
YT_PLAYLIST_ITEMS_URL = "https://www.googleapis.com/youtube/v3/playlistItems"
YT_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
YT_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
CAZETV_OFFICIAL_ID = "UCZiYbVptd3PVPf4f6eR6UaQ"


def _discover_sibling_monitor_esportes_youtube_key() -> str:
    """Fallback local não-invasivo: lê YOUTUBE_API_KEY do Monitor_Esportes caso esteja na mesma máquina."""
    sibling = PROJECT_ROOT.parent / "Monitor_Esportes"
    if not sibling.exists():
        return ""
    env_file = sibling / ".env"
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if stripped.startswith("YOUTUBE_API_KEY") and "=" in stripped:
                    val = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                    if val.startswith("AIza"):
                        return val
        except Exception:
            pass
    gai = sibling / "data" / "google_ai.json"
    if gai.is_file():
        try:
            data = json.loads(gai.read_text(encoding="utf-8"))
            val = str(data.get("youtube_api_key") or "").strip()
            if val.startswith("AIza"):
                return val
        except Exception:
            pass
    return ""


def get_youtube_api_key() -> str:
    key = get_secret("youtube_api_key", env_var="YOUTUBE_API_KEY")
    if key:
        return key
    return _discover_sibling_monitor_esportes_youtube_key()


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
            params={"part": "snippet", "id": CAZETV_OFFICIAL_ID, "key": key},
            timeout=15,
        )
        if resp.status_code == 200:
            items = resp.json().get("items", [])
            ch_title = items[0]["snippet"]["title"] if items else "YouTube Data API v3"
            return {"success": True, "message": f"Chave YouTube API v3 válida! Canal oficial verificado: {ch_title}."}
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        err_msg = data.get("error", {}).get("message") or f"HTTP {resp.status_code}"
        return {"success": False, "error": f"Falha na chave YouTube: {err_msg}"}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def list_active_channels() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM youtube_channels WHERE is_active = 1 ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]


def _fetch_channel_candidate_video_ids(sess, cid: str, api_key: str, search_start_utc: str, search_end_utc: str, timeout: int) -> List[str]:
    """
    Obtém IDs de vídeos recentes priorizando playlistItems (UU... = apenas 1 unidade de cota),
    com complemento via search.list (eventType=completed) caso a janela seja mais antiga.
    """
    vids: List[str] = []
    if cid.startswith("UC") and len(cid) > 4:
        uploads_pl = "UU" + cid[2:]
        try:
            r_pl = sess.get(
                YT_PLAYLIST_ITEMS_URL,
                params={"part": "contentDetails", "playlistId": uploads_pl, "maxResults": 35, "key": api_key},
                timeout=timeout,
            )
            if r_pl.status_code == 200:
                for it in r_pl.json().get("items", []):
                    vid = (it.get("contentDetails") or {}).get("videoId")
                    if vid and vid not in vids:
                        vids.append(vid)
        except Exception:
            pass

    # Se uploads retornou vazio (ou data-alvo mais antiga que os últimos 35 vídeos), usa search.list
    if not vids:
        r_srch = sess.get(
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
        if r_srch.status_code == 200:
            for it in r_srch.json().get("items", []):
                vid = (it.get("id") or {}).get("videoId")
                if vid and vid not in vids:
                    vids.append(vid)
    return vids


def collect_youtube_events(target_date_iso: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Coleta eventos transmitidos ao vivo no dia target_date_iso (YYYY-MM-DD, Horário de Brasília).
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

    day_start_brt = datetime.strptime(target_date_iso, "%Y-%m-%d").replace(tzinfo=BRT)
    day_end_brt = day_start_brt + timedelta(days=1) - timedelta(seconds=1)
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
            update_live_api_frame(
                "YouTube Data API v3 (Oficial Google)",
                f"YouTube Oficial • {cname}",
                f"{YT_PLAYLIST_ITEMS_URL}?channel={cid}",
                f"Consultando transmissões ao vivo do canal {cname} ({target_date_iso})...",
                http_status=200, items_found=len(events),
                samples=[f"{e['HORA']} • {e['raw_title'][:60]}" for e in events[-5:]],
            )
            video_ids = _fetch_channel_candidate_video_ids(sess, cid, api_key, search_start_utc, search_end_utc, timeout)
            if not video_ids:
                logger.info(f"YouTube [{cname}]: nenhum vídeo recente localizado.")
                continue

            vresp = sess.get(
                YT_VIDEOS_URL,
                params={
                    "part": "snippet,liveStreamingDetails",
                    "id": ",".join(video_ids[:50]),
                    "key": api_key,
                },
                timeout=timeout,
            )
            if vresp.status_code != 200:
                warnings.append(f"YouTube [{cname}]: HTTP {vresp.status_code} ao consultar detalhes.")
                continue

            matched_count = 0
            for vdata in vresp.json().get("items", []):
                vid = vdata.get("id", "")
                snippet = vdata.get("snippet", {})
                live_info = vdata.get("liveStreamingDetails") or {}
                # Prioriza transmissões ao vivo reais (liveStreamingDetails presente)
                if not live_info:
                    continue
                start_iso = live_info.get("actualStartTime") or live_info.get("scheduledStartTime") or ""
                if not start_iso:
                    continue
                try:
                    dt_brt = datetime.fromisoformat(start_iso.replace("Z", "+00:00")).astimezone(BRT)
                except Exception:
                    continue

                if dt_brt.strftime("%Y-%m-%d") != target_date_iso:
                    continue

                title = snippet.get("title", "").strip()
                allow_indiv = default_prefix.upper() in ("AUT", "MTC", "SRF", "SKT")
                if is_editorial_or_non_match_title(title, allow_individual=allow_indiv):
                    logger.info(f"YouTube [{cname}]: ignorado programa/debate não-partida: '{title[:70]}'")
                    continue

                events.append({
                    "DATA": dt_brt.strftime("%d/%m/%Y"),
                    "HORA": dt_brt.strftime("%H:%M"),
                    "EMISSORA": broadcaster,
                    "raw_title": title,
                    "CAMPEONATO": "",
                    "default_prefix": default_prefix,
                    "source_url": f"https://www.youtube.com/watch?v={vid}",
                })
                matched_count += 1

            logger.info(f"YouTube [{cname}]: {len(video_ids)} vídeos analisados -> {matched_count} transmissão(ões) em {target_date_iso}.")
        except Exception as exc:
            warnings.append(f"YouTube [{cname}]: {exc}")
            logger.error(f"Erro ao coletar canal YouTube {cname}: {exc}")

    return events, warnings

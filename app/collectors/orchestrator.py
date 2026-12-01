# app/collectors/orchestrator.py
"""
Orquestrador Central de Coleta de Eventos Esportivos.
Coordena os 3 conectores oficiais nativos (YouTube API v3, CBF/DCO, EPG Globo/ESPN)
mais todas as fontes oficiais aprendidas via Site Learner, garantindo:
  - Normalização canônica (6 colunas + prefixos)
  - Zero duplicações via chave composta UNIQUE no SQLite
  - Progresso ao vivo consultável pelo Dashboard
  - Telemetria de saúde por fonte + sinalização de Auto-Cura (needs_relearn)
  - Auto-Append opcional em Pasta1.xlsx após a coleta agendada
"""
import time
import json
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Optional

from app.config import TIMEZONE_NAME
from app.database import get_conn, get_all_settings
from app.normalizer import normalize_event_record
from app.excel_exporter import append_events_to_file
from app.collectors.youtube_collector import collect_youtube_events
from app.collectors.cbf_collector import collect_cbf_events
from app.collectors.epg_collector import collect_globo_epg_events, collect_espn_epg_events
from app.collectors.recipe_collector import execute_recipe
from app.log_manager import get_logger

logger = get_logger("Orchestrator")
BRT = ZoneInfo(TIMEZONE_NAME)

_LIVE_JOBS: Dict[int, Dict[str, Any]] = {}
_LOCK = threading.Lock()


def default_target_date_iso() -> str:
    days = int(get_all_settings().get("default_window_days", 1))
    return (datetime.now(BRT) - timedelta(days=max(0, days))).strftime("%Y-%m-%d")


def get_live_job_status(job_id: int) -> Optional[Dict[str, Any]]:
    with _LOCK:
        if job_id in _LIVE_JOBS:
            return dict(_LIVE_JOBS[job_id])
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM collection_jobs WHERE id = ?", (job_id,)).fetchone()
        if row:
            d = dict(row)
            try:
                d["summary"] = json.loads(d.get("summary_json") or "{}")
            except Exception:
                d["summary"] = {}
            return d
    return None


def _insert_normalized_events(events: List[Dict[str, Any]], actor: str = "collector") -> Dict[str, int]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    inserted = 0
    duplicates = 0
    with get_conn() as conn:
        for ev in events:
            cur = conn.execute(
                """INSERT OR IGNORE INTO events
                   (event_date, event_date_iso, broadcaster, event_time, home_team, away_team,
                    championship, prefix_code, source_slug, source_name, source_url, raw_title,
                    dedup_key, is_reviewed, is_manual, created_at, updated_at, updated_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?)""",
                (
                    ev["event_date"], ev["event_date_iso"], ev["broadcaster"], ev["event_time"],
                    ev["home_team"], ev["away_team"], ev["championship"], ev["prefix_code"],
                    ev.get("source_slug", ""), ev.get("source_name", ""), ev.get("source_url", ""),
                    ev.get("raw_title", ""), ev["dedup_key"], now, now, actor,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
            else:
                duplicates += 1
    return {"inserted": inserted, "duplicates": duplicates}


def _update_source_health(
    source_id: int,
    status: str,
    latency_ms: int,
    events_count: int,
    error_msg: str = "",
    needs_relearn: bool = False,
) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        conn.execute(
            """UPDATE sources
               SET last_status = ?, last_run_at = ?, last_latency_ms = ?,
                   last_events_count = ?, last_error = ?, needs_relearn = ?, updated_at = ?
               WHERE id = ?""",
            (status, now, latency_ms, events_count, error_msg[:500], 1 if needs_relearn else 0, now, source_id),
        )


def _run_single_source(src: Dict[str, Any], target_date_iso: str) -> Dict[str, Any]:
    t0 = time.time()
    stype = src["source_type"]
    slug = src["slug"]
    sname = src["name"]
    raw_events: List[Dict[str, Any]] = []
    warnings: List[str] = []
    normalized_events: List[Dict[str, Any]] = []

    fallback_dt = datetime.strptime(target_date_iso, "%Y-%m-%d").replace(tzinfo=BRT)

    try:
        if stype == "youtube_api":
            raw_events, warnings = collect_youtube_events(target_date_iso)
        elif stype == "cbf_api":
            raw_events, warnings = collect_cbf_events(target_date_iso)
        elif stype == "globo_epg":
            raw_events, warnings = collect_globo_epg_events(target_date_iso)
        elif stype == "espn_epg":
            raw_events, warnings = collect_espn_epg_events(target_date_iso)
        else:
            recipe = json.loads(src.get("recipe_json") or "{}")
            normalized_events, warnings = execute_recipe(
                recipe=recipe,
                source_url=src["url"],
                target_date_iso=target_date_iso,
                default_broadcaster=src.get("default_broadcaster", ""),
                default_prefix=src.get("default_prefix", ""),
                source_slug=slug,
                source_name=sname,
                filter_by_date=True,
            )

        if raw_events:
            for r in raw_events:
                norm = normalize_event_record(
                    r,
                    default_broadcaster=r.get("EMISSORA") or src.get("default_broadcaster", ""),
                    default_prefix=r.get("default_prefix") or src.get("default_prefix", ""),
                    fallback_date=fallback_dt,
                    source_slug=slug,
                    source_name=sname,
                )
                if norm and norm["event_date_iso"] == target_date_iso:
                    normalized_events.append(norm)

        latency_ms = int((time.time() - t0) * 1000)
        has_error = bool(warnings and not normalized_events)
        status = "warning" if warnings else "ok"
        needs_relearn = bool(not src.get("is_builtin") and has_error)
        _update_source_health(
            src["id"], status, latency_ms, len(normalized_events),
            "; ".join(warnings), needs_relearn=needs_relearn,
        )
        return {
            "slug": slug,
            "name": sname,
            "status": status,
            "events": normalized_events,
            "found": len(normalized_events),
            "warnings": warnings,
            "latency_ms": latency_ms,
        }
    except Exception as exc:
        latency_ms = int((time.time() - t0) * 1000)
        logger.error(f"Erro crítico no conector '{sname}': {exc}")
        _update_source_health(
            src["id"], "error", latency_ms, 0, str(exc),
            needs_relearn=(not src.get("is_builtin")),
        )
        return {
            "slug": slug,
            "name": sname,
            "status": "error",
            "events": [],
            "found": 0,
            "warnings": [str(exc)],
            "latency_ms": latency_ms,
        }


def run_collection_sync(
    target_date_iso: Optional[str] = None,
    source_slugs: Optional[List[str]] = None,
    trigger_type: str = "manual",
    triggered_by: str = "system",
    job_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Executa coleta completa (síncrona) e atualiza histórico no SQLite."""
    t_start = time.time()
    eff_date = target_date_iso or default_target_date_iso()
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with get_conn() as conn:
        if source_slugs:
            placeholders = ",".join("?" for _ in source_slugs)
            rows = conn.execute(f"SELECT * FROM sources WHERE slug IN ({placeholders}) ORDER BY id ASC", source_slugs).fetchall()
        else:
            rows = conn.execute("SELECT * FROM sources WHERE is_active = 1 ORDER BY id ASC").fetchall()
        sources = [dict(r) for r in rows]

        if job_id is None:
            cur = conn.execute(
                """INSERT INTO collection_jobs (trigger_type, triggered_by, target_date, status, started_at)
                   VALUES (?, ?, ?, 'running', ?)""",
                (trigger_type, triggered_by, eff_date, started_at),
            )
            job_id = cur.lastrowid

    with _LOCK:
        _LIVE_JOBS[job_id] = {
            "id": job_id,
            "status": "running",
            "target_date": eff_date,
            "trigger_type": trigger_type,
            "triggered_by": triggered_by,
            "total_sources": len(sources),
            "completed_sources": 0,
            "current_source": "",
            "events_found": 0,
            "events_inserted": 0,
            "duplicates_skipped": 0,
            "errors_count": 0,
            "per_source": [],
        }

    logger.info(f"Job #{job_id} iniciado ({trigger_type} por {triggered_by}) — data-alvo: {eff_date} ({len(sources)} fontes).")

    total_found = 0
    total_inserted = 0
    total_dups = 0
    total_errors = 0
    per_source_summary: List[Dict[str, Any]] = []

    for idx, src in enumerate(sources):
        with _LOCK:
            _LIVE_JOBS[job_id]["current_source"] = src["name"]

        res = _run_single_source(src, eff_date)
        counts = _insert_normalized_events(res["events"], actor=triggered_by)

        total_found += res["found"]
        total_inserted += counts["inserted"]
        total_dups += counts["duplicates"]
        if res["status"] == "error":
            total_errors += 1

        src_sum = {
            "slug": res["slug"],
            "name": res["name"],
            "status": res["status"],
            "found": res["found"],
            "inserted": counts["inserted"],
            "duplicates": counts["duplicates"],
            "latency_ms": res["latency_ms"],
            "warnings": res["warnings"],
        }
        per_source_summary.append(src_sum)

        with _LOCK:
            _LIVE_JOBS[job_id]["completed_sources"] = idx + 1
            _LIVE_JOBS[job_id]["events_found"] = total_found
            _LIVE_JOBS[job_id]["events_inserted"] = total_inserted
            _LIVE_JOBS[job_id]["duplicates_skipped"] = total_dups
            _LIVE_JOBS[job_id]["errors_count"] = total_errors
            _LIVE_JOBS[job_id]["per_source"] = list(per_source_summary)

    # Auto-append opcional no Excel mestre (Pasta1.xlsx)
    excel_info: Optional[Dict[str, Any]] = None
    settings = get_all_settings()
    if settings.get("excel_auto_append") and settings.get("excel_master_path") and total_inserted > 0:
        try:
            with get_conn() as conn:
                day_rows = conn.execute(
                    "SELECT * FROM events WHERE event_date_iso = ? ORDER BY event_time ASC, broadcaster ASC",
                    (eff_date,),
                ).fetchall()
            excel_info = append_events_to_file(
                settings["excel_master_path"],
                [dict(r) for r in day_rows],
                create_backup=bool(settings.get("excel_auto_backup", True)),
            )
        except Exception as exc:
            logger.error(f"Auto-append Excel falhou no Job #{job_id}: {exc}")
            excel_info = {"error": str(exc)}

    duration_ms = int((time.time() - t_start) * 1000)
    finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    final_status = "completed_with_errors" if total_errors > 0 else "completed"
    summary_obj = {"sources": per_source_summary, "excel_auto_append": excel_info}

    with get_conn() as conn:
        conn.execute(
            """UPDATE collection_jobs
               SET status = ?, finished_at = ?, duration_ms = ?,
                   events_found = ?, events_inserted = ?, duplicates_skipped = ?,
                   errors_count = ?, summary_json = ?
               WHERE id = ?""",
            (
                final_status, finished_at, duration_ms,
                total_found, total_inserted, total_dups, total_errors,
                json.dumps(summary_obj, ensure_ascii=False), job_id,
            ),
        )

    with _LOCK:
        _LIVE_JOBS[job_id].update({
            "status": final_status,
            "current_source": "",
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "summary": summary_obj,
        })

    logger.info(
        f"Job #{job_id} finalizado em {duration_ms}ms: +{total_inserted} novos, {total_dups} duplicatas bloqueadas, {total_errors} erros."
    )
    return get_live_job_status(job_id) or {}


def start_collection_async(
    target_date_iso: Optional[str] = None,
    source_slugs: Optional[List[str]] = None,
    trigger_type: str = "manual",
    triggered_by: str = "system",
) -> int:
    """Dispara a coleta em thread em segundo plano e retorna imediatamente o job_id para acompanhamento ao vivo."""
    eff_date = target_date_iso or default_target_date_iso()
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO collection_jobs (trigger_type, triggered_by, target_date, status, started_at)
               VALUES (?, ?, ?, 'running', ?)""",
            (trigger_type, triggered_by, eff_date, started_at),
        )
        job_id = cur.lastrowid

    th = threading.Thread(
        target=run_collection_sync,
        kwargs={
            "target_date_iso": eff_date,
            "source_slugs": source_slugs,
            "trigger_type": trigger_type,
            "triggered_by": triggered_by,
            "job_id": job_id,
        },
        daemon=True,
    )
    th.start()
    return job_id

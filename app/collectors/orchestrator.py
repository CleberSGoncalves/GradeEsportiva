# app/collectors/orchestrator.py
"""
Orquestrador Central de Coleta de Eventos Esportivos (v1.1.0).
Recursos:
  - Conectores oficiais calibrados (YouTube API v3, CBF/DCO, Globo Agenda, ESPN/Disney+) + Site Learner
  - Validação Cruzada (Selo de Confirmação Oficial quando >=2 fontes confirmam a mesma partida)
  - Coleta em Intervalo de Datas (Backfill De -> Até, até 14 dias)
  - Auto-Cura Proativa (Self-Healing): gera rascunho de nova receita quando fonte aprendida falha 2x seguidas
  - Progresso ao vivo + Auto-Append opcional em Pasta1.xlsx
"""
import time
import json
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Optional

from app.config import TIMEZONE_NAME
from app.database import get_conn, get_all_settings
from app.normalizer import normalize_event_record, normalize_slug
from app.excel_exporter import append_events_to_file
from app.collectors.base import reset_live_browser_frame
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


def _expand_date_range(start_iso: str, end_iso: Optional[str] = None, max_days: int = 14) -> List[str]:
    d1 = datetime.strptime(start_iso, "%Y-%m-%d")
    if not end_iso or end_iso == start_iso:
        return [start_iso]
    d2 = datetime.strptime(end_iso, "%Y-%m-%d")
    if d2 < d1:
        d1, d2 = d2, d1
    out: List[str] = []
    cur = d1
    while cur <= d2 and len(out) < max_days:
        out.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return out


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
    """
    Insere eventos novos garantindo zero duplicatas e realiza Validação Cruzada:
    - Se dedup_key já existir de outra fonte oficial, soma a nova fonte em confirmed_sources/confirmed_count.
    - Se a mesma partida (data + mandante + visitante) já existir de outra fonte, vincula confirmação cruzada.
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    inserted = 0
    duplicates = 0
    cross_confirmed = 0

    with get_conn() as conn:
        for ev in events:
            src_label = (ev.get("source_name") or ev.get("source_slug") or "Oficial").strip()
            init_sources = json.dumps([src_label], ensure_ascii=False)

            cur = conn.execute(
                """INSERT OR IGNORE INTO events
                   (event_date, event_date_iso, broadcaster, event_time, home_team, away_team,
                    championship, prefix_code, source_slug, source_name, source_url, raw_title,
                    dedup_key, confirmed_sources, confirmed_count, is_reviewed, is_manual,
                    created_at, updated_at, updated_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 0, ?, ?, ?)""",
                (
                    ev["event_date"], ev["event_date_iso"], ev["broadcaster"], ev["event_time"],
                    ev["home_team"], ev["away_team"], ev["championship"], ev["prefix_code"],
                    ev.get("source_slug", ""), src_label, ev.get("source_url", ""),
                    ev.get("raw_title", ""), ev["dedup_key"], init_sources, now, now, actor,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
                new_id = cur.lastrowid
                # Verifica validação cruzada com registros de outras fontes da mesma partida no mesmo dia
                h_slug = normalize_slug(ev["home_team"])
                a_slug = normalize_slug(ev["away_team"])
                if h_slug and a_slug:
                    peers = conn.execute(
                        "SELECT id, home_team, away_team, confirmed_sources FROM events WHERE event_date_iso = ? AND id != ?",
                        (ev["event_date_iso"], new_id),
                    ).fetchall()
                    merged_sources = [src_label]
                    for peer in peers:
                        if normalize_slug(peer["home_team"]) == h_slug and normalize_slug(peer["away_team"]) == a_slug:
                            try:
                                p_srcs = json.loads(peer["confirmed_sources"] or "[]")
                            except Exception:
                                p_srcs = []
                            for ps in p_srcs:
                                if ps and ps not in merged_sources:
                                    merged_sources.append(ps)
                            if src_label not in p_srcs:
                                p_srcs.append(src_label)
                                conn.execute(
                                    "UPDATE events SET confirmed_sources = ?, confirmed_count = ? WHERE id = ?",
                                    (json.dumps(p_srcs, ensure_ascii=False), len(p_srcs), peer["id"]),
                                )
                    if len(merged_sources) > 1:
                        conn.execute(
                            "UPDATE events SET confirmed_sources = ?, confirmed_count = ? WHERE id = ?",
                            (json.dumps(merged_sources, ensure_ascii=False), len(merged_sources), new_id),
                        )
                        cross_confirmed += 1
            else:
                duplicates += 1
                # Mescla selo de confirmação se a duplicata veio de uma 2ª fonte oficial!
                existing = conn.execute(
                    "SELECT id, confirmed_sources, source_url FROM events WHERE dedup_key = ?",
                    (ev["dedup_key"],),
                ).fetchone()
                if existing:
                    try:
                        srcs = json.loads(existing["confirmed_sources"] or "[]")
                    except Exception:
                        srcs = []
                    if src_label and src_label not in srcs:
                        srcs.append(src_label)
                        conn.execute(
                            """UPDATE events
                               SET confirmed_sources = ?, confirmed_count = ?,
                                   source_url = CASE WHEN source_url = '' THEN ? ELSE source_url END,
                                   updated_at = ?
                               WHERE id = ?""",
                            (json.dumps(srcs, ensure_ascii=False), len(srcs), ev.get("source_url", ""), now, existing["id"]),
                        )
                        cross_confirmed += 1

    return {"inserted": inserted, "duplicates": duplicates, "cross_confirmed": cross_confirmed}


def _attempt_proactive_self_heal(src: Dict[str, Any]) -> None:
    """Se uma fonte aprendida falhar 2x seguidas, tenta gerar um rascunho de nova receita em sandbox."""
    try:
        from app.site_learner import learn_site
        logger.info(f"Auto-Cura Proativa iniciada para fonte aprendida '{src['name']}'...")
        res = learn_site(
            url=src["url"],
            user_instruction=src.get("user_instruction") or src.get("description") or "",
            default_broadcaster=src.get("default_broadcaster") or "",
            default_prefix=src.get("default_prefix") or "",
            force_visible=False,
            operator="self_healer",
        )
        if res.get("success") and res.get("total_extracted", 0) > 0:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with get_conn() as conn:
                conn.execute(
                    """UPDATE sources
                       SET draft_recipe_json = ?, draft_preview_count = ?, draft_created_at = ?, needs_relearn = 1
                       WHERE id = ?""",
                    (json.dumps(res["recipe"], ensure_ascii=False), int(res["total_extracted"]), now, src["id"]),
                )
            logger.info(f"Auto-Cura gerou receita candidata para '{src['name']}' ({res['total_extracted']} eventos na prévia)!")
    except Exception as exc:
        logger.warning(f"Auto-Cura Proativa falhou para '{src['name']}': {exc}")


def _update_source_health(
    src: Dict[str, Any],
    status: str,
    latency_ms: int,
    events_count: int,
    error_msg: str = "",
    failed_run: bool = False,
) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prev_fails = int(src.get("consecutive_failures") or 0)
    new_fails = (prev_fails + 1) if failed_run else 0
    needs_relearn = 1 if (not src.get("is_builtin") and new_fails >= 1) else 0

    with get_conn() as conn:
        conn.execute(
            """UPDATE sources
               SET last_status = ?, last_run_at = ?, last_latency_ms = ?,
                   last_events_count = ?, last_error = ?, needs_relearn = ?,
                   consecutive_failures = ?, updated_at = ?
               WHERE id = ?""",
            (status, now, latency_ms, events_count, error_msg[:500], needs_relearn, new_fails, now, src["id"]),
        )

    # Dispara Auto-Cura Proativa se fonte aprendida falhou 2x consecutivas
    if not src.get("is_builtin") and new_fails >= 2 and not src.get("draft_recipe_json"):
        threading.Thread(target=_attempt_proactive_self_heal, args=(src,), daemon=True).start()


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
        failed_run = bool(warnings and not normalized_events)
        status = "warning" if warnings else "ok"
        _update_source_health(src, status, latency_ms, len(normalized_events), "; ".join(warnings), failed_run=failed_run)
        return {
            "slug": slug,
            "name": sname,
            "date": target_date_iso,
            "status": status,
            "events": normalized_events,
            "found": len(normalized_events),
            "warnings": warnings,
            "latency_ms": latency_ms,
        }
    except Exception as exc:
        latency_ms = int((time.time() - t0) * 1000)
        logger.error(f"Erro crítico no conector '{sname}': {exc}")
        _update_source_health(src, "error", latency_ms, 0, str(exc), failed_run=True)
        return {
            "slug": slug,
            "name": sname,
            "date": target_date_iso,
            "status": "error",
            "events": [],
            "found": 0,
            "warnings": [str(exc)],
            "latency_ms": latency_ms,
        }


def run_collection_sync(
    target_date_iso: Optional[str] = None,
    target_date_end_iso: Optional[str] = None,
    source_slugs: Optional[List[str]] = None,
    trigger_type: str = "manual",
    triggered_by: str = "system",
    job_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Executa coleta completa (1 dia ou intervalo backfill De -> Até) e atualiza histórico no SQLite."""
    t_start = time.time()
    eff_start = target_date_iso or default_target_date_iso()
    dates = _expand_date_range(eff_start, target_date_end_iso)
    date_label = eff_start if len(dates) == 1 else f"{dates[0]}..{dates[-1]}"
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
                (trigger_type, triggered_by, date_label, started_at),
            )
            job_id = cur.lastrowid

    total_steps = max(1, len(sources) * len(dates))
    with _LOCK:
        _LIVE_JOBS[job_id] = {
            "id": job_id,
            "status": "running",
            "target_date": date_label,
            "dates": dates,
            "current_date": dates[0],
            "trigger_type": trigger_type,
            "triggered_by": triggered_by,
            "total_sources": total_steps,
            "completed_sources": 0,
            "current_source": "",
            "events_found": 0,
            "events_inserted": 0,
            "duplicates_skipped": 0,
            "cross_confirmed": 0,
            "errors_count": 0,
            "per_source": [],
        }

    reset_live_browser_frame(f"Iniciando coleta oficial para {date_label}...")
    logger.info(f"Job #{job_id} iniciado ({trigger_type} por {triggered_by}) — período: {date_label} ({len(dates)} dia(s), {len(sources)} fontes).")

    total_found = 0
    total_inserted = 0
    total_dups = 0
    total_cross = 0
    total_errors = 0
    per_source_summary: List[Dict[str, Any]] = []
    step_idx = 0

    for d_iso in dates:
        for src in sources:
            step_idx += 1
            with _LOCK:
                _LIVE_JOBS[job_id]["current_date"] = d_iso
                _LIVE_JOBS[job_id]["current_source"] = f"{src['name']} ({d_iso})" if len(dates) > 1 else src["name"]

            res = _run_single_source(src, d_iso)
            counts = _insert_normalized_events(res["events"], actor=triggered_by)

            total_found += res["found"]
            total_inserted += counts["inserted"]
            total_dups += counts["duplicates"]
            total_cross += counts["cross_confirmed"]
            if res["status"] == "error":
                total_errors += 1

            src_sum = {
                "slug": res["slug"],
                "name": f"{res['name']} ({d_iso})" if len(dates) > 1 else res["name"],
                "status": res["status"],
                "found": res["found"],
                "inserted": counts["inserted"],
                "duplicates": counts["duplicates"],
                "cross_confirmed": counts["cross_confirmed"],
                "latency_ms": res["latency_ms"],
                "warnings": res["warnings"],
            }
            per_source_summary.append(src_sum)

            with _LOCK:
                _LIVE_JOBS[job_id]["completed_sources"] = step_idx
                _LIVE_JOBS[job_id]["events_found"] = total_found
                _LIVE_JOBS[job_id]["events_inserted"] = total_inserted
                _LIVE_JOBS[job_id]["duplicates_skipped"] = total_dups
                _LIVE_JOBS[job_id]["cross_confirmed"] = total_cross
                _LIVE_JOBS[job_id]["errors_count"] = total_errors
                _LIVE_JOBS[job_id]["per_source"] = list(per_source_summary)

    # Auto-append opcional no Excel mestre (Pasta1.xlsx)
    excel_info: Optional[Dict[str, Any]] = None
    settings = get_all_settings()
    if settings.get("excel_auto_append") and settings.get("excel_master_path") and total_inserted > 0:
        try:
            with get_conn() as conn:
                day_rows = conn.execute(
                    "SELECT * FROM events WHERE event_date_iso >= ? AND event_date_iso <= ? ORDER BY event_date_iso ASC, event_time ASC, broadcaster ASC",
                    (dates[0], dates[-1]),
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
    summary_obj = {"sources": per_source_summary, "cross_confirmed": total_cross, "excel_auto_append": excel_info}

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
        f"Job #{job_id} finalizado em {duration_ms}ms: +{total_inserted} novos, {total_cross} confirmados cruzados, {total_dups} duplicatas, {total_errors} erros."
    )
    return get_live_job_status(job_id) or {}


def start_collection_async(
    target_date_iso: Optional[str] = None,
    target_date_end_iso: Optional[str] = None,
    source_slugs: Optional[List[str]] = None,
    trigger_type: str = "manual",
    triggered_by: str = "system",
) -> int:
    eff_start = target_date_iso or default_target_date_iso()
    dates = _expand_date_range(eff_start, target_date_end_iso)
    date_label = eff_start if len(dates) == 1 else f"{dates[0]}..{dates[-1]}"
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO collection_jobs (trigger_type, triggered_by, target_date, status, started_at)
               VALUES (?, ?, ?, 'running', ?)""",
            (trigger_type, triggered_by, date_label, started_at),
        )
        job_id = cur.lastrowid

    th = threading.Thread(
        target=run_collection_sync,
        kwargs={
            "target_date_iso": eff_start,
            "target_date_end_iso": target_date_end_iso,
            "source_slugs": source_slugs,
            "trigger_type": trigger_type,
            "triggered_by": triggered_by,
            "job_id": job_id,
        },
        daemon=True,
    )
    th.start()
    return job_id

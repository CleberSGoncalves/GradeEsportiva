# app/scheduler_service.py
"""
Agendador Interno Diário da Central de Grade Esportiva (APScheduler).
Dispara automaticamente a coleta diária (padrão 09:00 Horário de Brasília / America/Sao_Paulo)
para os eventos do dia anterior (D-1), substituindo completamente scripts PowerShell externos.
"""
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Dict, Any, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import TIMEZONE_NAME
from app.database import get_all_settings
from app.collectors.orchestrator import run_collection_sync, default_target_date_iso
from app.log_manager import get_logger

logger = get_logger("Scheduler")
BRT = ZoneInfo(TIMEZONE_NAME)

JOB_ID = "daily_sports_collection"
_scheduler: Optional[BackgroundScheduler] = None


def _scheduled_collection_job():
    target_iso = default_target_date_iso()
    logger.info(f"Disparo automático agendado iniciado para data-alvo {target_iso}.")
    try:
        run_collection_sync(
            target_date_iso=target_iso,
            trigger_type="scheduled",
            triggered_by="scheduler_09h",
        )
    except Exception as exc:
        logger.error(f"Falha no job agendado diário: {exc}")


def start_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        reconfigure_scheduler()
        return
    _scheduler = BackgroundScheduler(timezone=TIMEZONE_NAME)
    _scheduler.start()
    reconfigure_scheduler()
    logger.info("Agendador interno APScheduler inicializado (America/Sao_Paulo).")


def reconfigure_scheduler() -> None:
    global _scheduler
    if _scheduler is None or not _scheduler.running:
        return

    settings = get_all_settings()
    enabled = bool(settings.get("schedule_enabled", True))
    sched_time = str(settings.get("schedule_time", "09:00") or "09:00").strip()

    try:
        parts = sched_time.split(":")
        hour = max(0, min(23, int(parts[0])))
        minute = max(0, min(59, int(parts[1]))) if len(parts) > 1 else 0
    except Exception:
        hour, minute = 9, 0

    existing = _scheduler.get_job(JOB_ID)
    if existing:
        _scheduler.remove_job(JOB_ID)

    if enabled:
        trigger = CronTrigger(hour=hour, minute=minute, timezone=TIMEZONE_NAME)
        _scheduler.add_job(
            _scheduled_collection_job,
            trigger=trigger,
            id=JOB_ID,
            name="Coleta Diária de Grade Esportiva (D-1)",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=1800,
        )
        logger.info(f"Coleta automática agendada diariamente às {hour:02d}:{minute:02d} (BRT).")
    else:
        logger.info("Coleta automática diária pausada via Configurações.")


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info("Agendador interno encerrado.")


def get_scheduler_status() -> Dict[str, Any]:
    settings = get_all_settings()
    enabled = bool(settings.get("schedule_enabled", True))
    sched_time = str(settings.get("schedule_time", "09:00"))
    next_run_iso = None
    next_run_human = "Pausado"
    seconds_until = None

    if _scheduler is not None and _scheduler.running:
        job = _scheduler.get_job(JOB_ID)
        if job and job.next_run_time:
            nrt = job.next_run_time.astimezone(BRT)
            next_run_iso = nrt.isoformat()
            next_run_human = nrt.strftime("%d/%m/%Y às %H:%M BRT")
            seconds_until = max(0, int((nrt - datetime.now(BRT)).total_seconds()))

    return {
        "enabled": enabled,
        "schedule_time": sched_time,
        "timezone": TIMEZONE_NAME,
        "running": bool(_scheduler is not None and _scheduler.running),
        "next_run_iso": next_run_iso,
        "next_run_human": next_run_human,
        "seconds_until": seconds_until,
    }

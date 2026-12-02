# app/scheduler_service.py
"""
Agendador Interno Diário da Central de Grade Esportiva (APScheduler).
Gerencia 2 rotinas diárias no Horário de Brasília (America/Sao_Paulo):
  1. 09:00 BRT: Coleta automática da Grade Esportiva do dia anterior (D-1).
  2. 10:00 BRT: Radar automático de descoberta de novas fontes oficiais e alternativas.
"""
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Dict, Any, Optional, Tuple

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import TIMEZONE_NAME
from app.database import get_all_settings
from app.collectors.orchestrator import run_collection_sync, default_target_date_iso
from app.source_discovery import run_source_discovery_sync
from app.log_manager import get_logger

logger = get_logger("Scheduler")
BRT = ZoneInfo(TIMEZONE_NAME)

JOB_ID = "daily_sports_collection"
DISCOVERY_JOB_ID = "daily_source_discovery"
_scheduler: Optional[BackgroundScheduler] = None


def _parse_hhmm(raw: str, default_h: int, default_m: int = 0) -> Tuple[int, int]:
    try:
        parts = str(raw or "").strip().split(":")
        h = max(0, min(23, int(parts[0])))
        m = max(0, min(59, int(parts[1]))) if len(parts) > 1 else 0
        return h, m
    except Exception:
        return default_h, default_m


def _scheduled_collection_job():
    target_iso = default_target_date_iso()
    logger.info(f"Disparo automático agendado (09h) iniciado para data-alvo {target_iso}.")
    try:
        run_collection_sync(
            target_date_iso=target_iso,
            trigger_type="scheduled",
            triggered_by="scheduler_09h",
        )
    except Exception as exc:
        logger.error(f"Falha no job agendado diário: {exc}")


def _scheduled_discovery_job():
    logger.info("Disparo automático do Radar de Descoberta de Novas Fontes (10h) iniciado.")
    try:
        run_source_discovery_sync(triggered_by="scheduler_10h")
    except Exception as exc:
        logger.error(f"Falha no Radar de Descoberta agendado: {exc}")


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

    # 1. Job diário de coleta (padrão 09:00 BRT)
    enabled = bool(settings.get("schedule_enabled", True))
    h1, m1 = _parse_hhmm(settings.get("schedule_time", "09:00"), 9, 0)
    if _scheduler.get_job(JOB_ID):
        _scheduler.remove_job(JOB_ID)
    if enabled:
        _scheduler.add_job(
            _scheduled_collection_job,
            trigger=CronTrigger(hour=h1, minute=m1, timezone=TIMEZONE_NAME),
            id=JOB_ID,
            name="Coleta Diária de Grade Esportiva (D-1)",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=1800,
        )
        logger.info(f"Coleta automática agendada diariamente às {h1:02d}:{m1:02d} (BRT).")
    else:
        logger.info("Coleta automática diária pausada via Configurações.")

    # 2. Job diário do Radar de Descoberta de Fontes (padrão 10:00 BRT)
    disc_enabled = bool(settings.get("discovery_enabled", True))
    h2, m2 = _parse_hhmm(settings.get("discovery_time", "10:00"), 10, 0)
    if _scheduler.get_job(DISCOVERY_JOB_ID):
        _scheduler.remove_job(DISCOVERY_JOB_ID)
    if disc_enabled:
        _scheduler.add_job(
            _scheduled_discovery_job,
            trigger=CronTrigger(hour=h2, minute=m2, timezone=TIMEZONE_NAME),
            id=DISCOVERY_JOB_ID,
            name="Radar Diário de Descoberta de Novas Fontes",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=1800,
        )
        logger.info(f"Radar de Descoberta de Fontes agendado diariamente às {h2:02d}:{m2:02d} (BRT).")
    else:
        logger.info("Radar diário de Descoberta de Fontes pausado via Configurações.")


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
    disc_enabled = bool(settings.get("discovery_enabled", True))
    disc_time = str(settings.get("discovery_time", "10:00"))

    next_run_iso = None
    next_run_human = "Pausado"
    seconds_until = None
    disc_next_human = "Pausado"

    if _scheduler is not None and _scheduler.running:
        job = _scheduler.get_job(JOB_ID)
        if job and job.next_run_time:
            nrt = job.next_run_time.astimezone(BRT)
            next_run_iso = nrt.isoformat()
            next_run_human = nrt.strftime("%d/%m/%Y às %H:%M BRT")
            seconds_until = max(0, int((nrt - datetime.now(BRT)).total_seconds()))

        djob = _scheduler.get_job(DISCOVERY_JOB_ID)
        if djob and djob.next_run_time:
            dnrt = djob.next_run_time.astimezone(BRT)
            disc_next_human = dnrt.strftime("%d/%m/%Y às %H:%M BRT")

    return {
        "enabled": enabled,
        "schedule_time": sched_time,
        "discovery_enabled": disc_enabled,
        "discovery_time": disc_time,
        "discovery_next_run_human": disc_next_human,
        "timezone": TIMEZONE_NAME,
        "running": bool(_scheduler is not None and _scheduler.running),
        "next_run_iso": next_run_iso,
        "next_run_human": next_run_human,
        "seconds_until": seconds_until,
    }

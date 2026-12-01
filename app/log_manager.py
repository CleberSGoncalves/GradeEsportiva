# app/log_manager.py
"""
Gerenciador Central de Logs Estruturados da GradeEsportiva.
Registra logs rotacionados em arquivo com categorização por módulo/conector
e fornece leitura rápida (tail), filtros por severidade/fonte/texto e exportação.
"""
import os
import re
import sys
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional

from app.config import LOG_FILE, LOGS_DIR

_LOGGER_INITIALIZED = False

LOG_LINE_RE = re.compile(
    r"^\[(?P<ts>[^\]]+)\]\s+\[(?P<level>[^\]]+)\]\s+\[(?P<module>[^\]]+)\]\s+(?P<msg>.*)$"
)


def setup_logging() -> logging.Logger:
    global _LOGGER_INITIALIZED
    root = logging.getLogger("GradeEsportiva")
    if _LOGGER_INITIALIZED and root.handlers:
        return root

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    file_handler = RotatingFileHandler(
        str(LOG_FILE),
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    if sys.stderr and not getattr(sys.stderr, "closed", False):
        try:
            stream_handler = logging.StreamHandler(sys.stderr)
            stream_handler.setFormatter(fmt)
            root.addHandler(stream_handler)
        except Exception:
            pass

    root.propagate = False
    _LOGGER_INITIALIZED = True
    return root


def get_logger(component: str = "Core") -> logging.Logger:
    setup_logging()
    return logging.getLogger(f"GradeEsportiva.{component}")


def _tail_lines(file_path: Path, max_lines: int = 400) -> List[str]:
    if not file_path.exists() or file_path.stat().st_size == 0:
        return []
    try:
        lines: List[bytes] = []
        buffer_size = 8192
        with open(file_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            remaining = f.tell()
            data = b""
            while remaining > 0 and len(lines) <= max_lines:
                read_size = min(buffer_size, remaining)
                remaining -= read_size
                f.seek(remaining, os.SEEK_SET)
                data = f.read(read_size) + data
                lines = data.splitlines()
        return [ln.decode("utf-8", errors="replace") for ln in lines[-max_lines:]]
    except Exception as exc:
        return [f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] [GradeEsportiva.LogManager] Falha ao ler log: {exc}"]


def _normalize_severity(level_str: str, message: str) -> str:
    lv = level_str.upper()
    if lv in ("ERROR", "CRITICAL", "FATAL"):
        return "ERROR"
    if lv in ("WARNING", "WARN"):
        return "WARNING"
    low = message.lower()
    if any(k in low for k in ("traceback", "exception", "falha crítica", "erro fatal")):
        return "ERROR"
    return "INFO"


def read_logs(
    limit: int = 200,
    severity: Optional[str] = None,
    module: Optional[str] = None,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    raw_lines = _tail_lines(LOG_FILE, max_lines=max(limit * 4, 600))
    parsed: List[Dict[str, Any]] = []
    available_modules = set()

    sev_filter = severity.upper().strip() if severity and severity.upper() != "ALL" else None
    mod_filter = module.lower().strip() if module and module.upper() != "ALL" else None
    q_filter = search.lower().strip() if search else None

    for raw in raw_lines:
        line = raw.strip()
        if not line:
            continue
        m = LOG_LINE_RE.match(line)
        if m:
            ts = m.group("ts")
            lvl = m.group("level")
            mod_full = m.group("module")
            mod = mod_full.replace("GradeEsportiva.", "")
            msg = m.group("msg")
        else:
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            lvl = "INFO"
            mod = "System"
            msg = line

        sev = _normalize_severity(lvl, msg)
        available_modules.add(mod)

        if sev_filter and sev != sev_filter:
            continue
        if mod_filter and mod_filter not in mod.lower():
            continue
        if q_filter and q_filter not in line.lower():
            continue

        parsed.append({
            "timestamp": ts,
            "severity": sev,
            "module": mod,
            "message": msg,
            "raw": line,
        })

    # Mais recentes primeiro para visualização NOC
    parsed = parsed[-limit:]
    parsed.reverse()

    counts = {
        "total": len(parsed),
        "info": sum(1 for r in parsed if r["severity"] == "INFO"),
        "warning": sum(1 for r in parsed if r["severity"] == "WARNING"),
        "error": sum(1 for r in parsed if r["severity"] == "ERROR"),
    }

    return {
        "logs": parsed,
        "counts": counts,
        "modules": sorted(available_modules),
        "log_file": str(LOG_FILE),
        "file_size_kb": round(LOG_FILE.stat().st_size / 1024, 1) if LOG_FILE.exists() else 0.0,
    }


def clear_logs() -> bool:
    try:
        LOG_FILE.write_text("", encoding="utf-8")
        get_logger("LogManager").info("Arquivo de log limpo manualmente pelo administrador.")
        return True
    except Exception:
        return False

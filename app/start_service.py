# app/start_service.py
"""
Entrypoint silencioso em segundo plano da Central de Grade Esportiva (Porta 8095).
Compatível com pythonw.exe (sem janelas CMD), gerencia PID e direciona saída para logs.
"""
import os
import sys
import time
import signal
import traceback
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from app.config import PORT, HOST, PID_FILE, LOG_FILE, DATA_DIR, LOGS_DIR

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)

_log_out = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
try:
    sys.stdout = _log_out
    sys.stderr = _log_out
except Exception:
    pass

if sys.stdin is None or getattr(sys.stdin, "closed", False):
    try:
        sys.stdin = open(os.devnull, "r", encoding="utf-8")
    except Exception:
        pass


def write_pid():
    pid = os.getpid()
    PID_FILE.write_text(str(pid), encoding="utf-8")
    _log_out.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [INFO] [GradeEsportiva.Service] Iniciado com PID: {pid} (Porta {PORT})\n")
    _log_out.flush()


def cleanup(*args):
    _log_out.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [INFO] [GradeEsportiva.Service] Finalizando serviço...\n")
    _log_out.flush()
    if PID_FILE.exists():
        try:
            PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass
    sys.exit(0)


signal.signal(signal.SIGINT, cleanup)
signal.signal(signal.SIGTERM, cleanup)

if __name__ == "__main__":
    import uvicorn
    write_pid()
    try:
        uvicorn.run("app.app:app", host=HOST, port=PORT, log_level="info", access_log=True)
    except Exception as exc:
        _log_out.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] [GradeEsportiva.Service] Erro fatal: {exc}\n")
        traceback.print_exc(file=_log_out)
        _log_out.flush()
    finally:
        cleanup()

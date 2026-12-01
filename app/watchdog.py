# app/watchdog.py
"""
Watchdog 24x7 da Central de Grade Esportiva.
Verifica a cada 5 minutos se a porta 8095 e o endpoint /api/health estão ativos;
caso contrário, ressuscita o serviço automaticamente em segundo plano.
"""
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import PORT, LOGS_DIR
from app import service_manager


def check_and_revive():
    st = service_manager.get_service_status()
    healthy = st.get("is_port_listening") and st.get("api_online")
    if not healthy:
        time.sleep(4)
        st = service_manager.get_service_status()
        healthy = st.get("is_port_listening") and st.get("api_online")

    if not healthy:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        wlog = LOGS_DIR / "watchdog.log"
        with open(wlog, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [Watchdog] GradeEsportiva offline na porta {PORT}. Reiniciando...\n")
        service_manager.restart_service()


if __name__ == "__main__":
    check_and_revive()

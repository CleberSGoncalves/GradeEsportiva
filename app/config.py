# app/config.py
"""
Configurações centrais da Central de Grade Esportiva (GradeEsportiva).
Projetada para coexistir na mesma máquina que o Monitor_Servicos (porta 8092)
utilizando porta dedicada 8095, banco SQLite WAL isolado e serviço Windows próprio.
"""
import os
import json
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
DATA_DIR = Path(os.environ.get("GRADE_DATA_DIR", str(APP_DIR / "data")))
LOGS_DIR = Path(os.environ.get("GRADE_LOGS_DIR", str(APP_DIR / "logs")))
EXPORTS_DIR = DATA_DIR / "exports"

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)
EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "grade_esportiva.db"
SECRETS_FILE = DATA_DIR / "secrets.json"
LDAP_CONFIG_FILE = DATA_DIR / "ldap_config.json"
LOG_FILE = LOGS_DIR / "grade_esportiva.log"
PID_FILE = DATA_DIR / "service.pid"

# Rede e Servidor (Porta 8095 dedicada para não conflitar com Monitor_Servicos 8092)
PORT = int(os.environ.get("GRADE_PORT", "8095"))
HOST = os.environ.get("GRADE_HOST", "0.0.0.0")
APP_TITLE = "Central de Grade Esportiva - IBOPE Repucom"
APP_VERSION = "1.2.1"

# Serviço Windows (Nomes exclusivos)
TASK_NAME = "GradeEsportiva_Dashboard"
WATCHDOG_TASK_NAME = "GradeEsportiva_Watchdog"
FIREWALL_RULE_NAME = f"GradeEsportiva_Dashboard_{PORT}"

# Fuso Horário Oficial (Horário de Brasília)
TIMEZONE_NAME = "America/Sao_Paulo"

# Credenciais Padrão de Contingência Local (alinhadas ao Monitor_Servicos)
DEFAULT_ADMIN_USER = os.environ.get("GRADE_ADMIN_USER", "suportesmme")
DEFAULT_ADMIN_PASS = os.environ.get("GRADE_ADMIN_PASS", "CSp@ss2020")

# Colunas Canônicas Obrigatórias do Blueprint (ordem exata)
CANONICAL_COLUMNS = [
    "DATA",
    "EMISSORA",
    "HORA",
    "TIME CASA",
    "TIME VISITANTE",
    "CAMPEONATO",
]


def load_version_info() -> dict:
    vfile = PROJECT_ROOT / "version.json"
    if vfile.exists():
        try:
            return json.loads(vfile.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"version": APP_VERSION, "app_name": APP_TITLE, "port": PORT}

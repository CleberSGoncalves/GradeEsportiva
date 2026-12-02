# app/service_manager.py
r"""
Gerenciador de Serviço Windows 24x7 da Central de Grade Esportiva (GradeEsportiva).
Segue o mesmo padrão seguro e validado do Monitor_Servicos, utilizando porta exclusiva 8095
e tarefas exclusivas (GradeEsportiva_Dashboard + GradeEsportiva_Watchdog) para coexistir
sem conflitos na mesma máquina do Monitor_Servicos.

Uso:
  python app/service_manager.py install
  python app/service_manager.py start
  python app/service_manager.py stop
  python app/service_manager.py restart
  python app/service_manager.py status
  python app/service_manager.py uninstall
"""
import sys
import time
import subprocess
import urllib.request
from pathlib import Path
from typing import Dict, Any, Optional

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import PORT, PID_FILE, LOG_FILE, TASK_NAME, WATCHDOG_TASK_NAME

SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0


def find_pythonw() -> str:
    pw = Path(sys.executable).parent / "pythonw.exe"
    return str(pw) if pw.exists() else sys.executable


def get_running_service_pid() -> Optional[int]:
    if PID_FILE.exists():
        try:
            pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            res = subprocess.run(
                f'tasklist /FI "PID eq {pid}" /NH',
                shell=True, capture_output=True, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS,
            )
            if str(pid) in res.stdout:
                return pid
        except Exception:
            pass

    try:
        out = subprocess.check_output(
            f'netstat -ano | findstr ":{PORT}"',
            shell=True, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS,
        )
        for line in out.splitlines():
            parts = line.strip().split()
            if len(parts) >= 5 and "LISTENING" in parts:
                pid = int(parts[-1])
                if pid > 0:
                    return pid
    except Exception:
        pass
    return None


def is_port_listening(port: int = PORT) -> bool:
    try:
        out = subprocess.check_output(
            f'netstat -ano | findstr ":{port}"',
            shell=True, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS,
        )
        return "LISTENING" in out
    except Exception:
        return False


def get_service_status() -> Dict[str, Any]:
    import json
    pid = get_running_service_pid()
    listening = pid is not None and is_port_listening(PORT)
    api_online = False
    if listening:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/health", headers={"User-Agent": "GradeWatchdog/1.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                    api_online = (payload.get("service") == "GradeEsportiva")
        except Exception:
            api_online = False

    task_installed = False
    try:
        r = subprocess.run(
            f'schtasks /Query /TN "{TASK_NAME}"',
            shell=True, capture_output=True, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS,
        )
        task_installed = (r.returncode == 0)
    except Exception:
        pass

    return {
        "status": "ONLINE" if (listening and api_online) else ("STARTING" if listening else "OFFLINE"),
        "pid": pid,
        "port": PORT,
        "is_port_listening": listening,
        "api_online": api_online,
        "windows_task_installed": task_installed,
        "log_file": str(LOG_FILE),
    }


def install_windows_tasks() -> bool:
    pythonw = find_pythonw()
    start_script = str(APP_DIR / "start_service.py")
    watchdog_script = str(APP_DIR / "watchdog.py")

    cmd_main = (
        f'schtasks /Create /TN "{TASK_NAME}" '
        f'/TR "\\"{pythonw}\\" \\"{start_script}\\"" '
        f'/SC ONLOGON /RL HIGHEST /F'
    )
    cmd_wd = (
        f'schtasks /Create /TN "{WATCHDOG_TASK_NAME}" '
        f'/TR "\\"{pythonw}\\" \\"{watchdog_script}\\"" '
        f'/SC MINUTE /MO 5 /RL HIGHEST /F'
    )

    r1 = subprocess.run(cmd_main, shell=True, capture_output=True, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS)
    r2 = subprocess.run(cmd_wd, shell=True, capture_output=True, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS)

    if r1.returncode == 0:
        print(f"[OK] Tarefa principal '{TASK_NAME}' instalada (auto-início no logon).")
    else:
        print(f"[AVISO] Falha ao registrar '{TASK_NAME}': {r1.stderr.strip() or r1.stdout.strip()}")

    if r2.returncode == 0:
        print(f"[OK] Watchdog 24x7 '{WATCHDOG_TASK_NAME}' instalado (checagem a cada 5 minutos).")
    else:
        print(f"[AVISO] Falha ao registrar Watchdog: {r2.stderr.strip() or r2.stdout.strip()}")

    return r1.returncode == 0


def uninstall_windows_tasks() -> None:
    stop_service()
    for tname in (TASK_NAME, WATCHDOG_TASK_NAME):
        res = subprocess.run(f'schtasks /Delete /TN "{tname}" /F', shell=True, capture_output=True, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS)
        if res.returncode == 0:
            print(f"[OK] Tarefa '{tname}' removida.")
        else:
            print(f"[INFO] Tarefa '{tname}' não estava registrada.")


def start_service() -> bool:
    print("==================================================================")
    print(f" [*] INICIANDO GRADE ESPORTIVA 24x7 (Porta {PORT})...")
    print("==================================================================")

    current_pid = get_running_service_pid()
    if current_pid and is_port_listening(PORT):
        print(f"[!] O serviço já está em execução (PID: {current_pid}).")
        print(f"    Acesso local: http://127.0.0.1:{PORT}")
        return True

    pythonw = find_pythonw()
    start_script = str(APP_DIR / "start_service.py")

    # 1. Espelho do Monitor_Servicos: tenta iniciar via Tarefa Agendada nativa do Windows se instalada
    started = False
    task_res = subprocess.run(
        f'schtasks /Query /TN "{TASK_NAME}"',
        shell=True, capture_output=True, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS,
    )
    if task_res.returncode == 0:
        print(f"[*] Disparando via Tarefa Agendada '{TASK_NAME}'...")
        subprocess.run(
            f'schtasks /Run /TN "{TASK_NAME}"',
            shell=True, capture_output=True, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS,
        )
        for _ in range(5):
            time.sleep(1)
            if is_port_listening(PORT):
                started = True
                break

    if not started and not is_port_listening(PORT):
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | detached | SUBPROCESS_FLAGS

        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as log_out:
            subprocess.Popen(
                [pythonw, start_script],
                cwd=str(PROJECT_ROOT),
                creationflags=flags,
                stdout=log_out,
                stderr=log_out,
                stdin=subprocess.DEVNULL,
            )

    for _ in range(25):
        time.sleep(1)
        if is_port_listening(PORT):
            break

    st = get_service_status()
    if st["is_port_listening"]:
        print(f"[OK] Grade Esportiva ONLINE! PID: {st['pid']} | Porta: {PORT}")
        print(f"     Acesso Local: http://127.0.0.1:{PORT}")
        return True
    print(f"[ERRO] Não foi possível confirmar abertura da porta {PORT}. Verifique: {LOG_FILE}")
    return False


def stop_service() -> bool:
    pid = get_running_service_pid()
    if not pid:
        print("[INFO] Serviço Grade Esportiva já está parado.")
        PID_FILE.unlink(missing_ok=True)
        return True
    print(f"[*] Encerrando Grade Esportiva (PID {pid})...")
    subprocess.run(f"taskkill /PID {pid} /F", shell=True, capture_output=True, text=True, creationflags=SUBPROCESS_FLAGS)
    time.sleep(1)
    PID_FILE.unlink(missing_ok=True)
    if not is_port_listening(PORT):
        print(f"[OK] Serviço parado e porta {PORT} liberada.")
        return True
    print(f"[AVISO] Porta {PORT} ainda ocupada.")
    return False


def restart_service() -> bool:
    stop_service()
    time.sleep(1.5)
    return start_service()


def print_status():
    st = get_service_status()
    print("==================================================================")
    print("  STATUS DO SERVIÇO — CENTRAL DE GRADE ESPORTIVA")
    print("==================================================================")
    print(f"  Status          : {st['status']}")
    print(f"  PID             : {st['pid'] or '-'}")
    print(f"  Porta HTTP      : {st['port']}")
    print(f"  API /api/health : {'OK' if st['api_online'] else 'OFFLINE'}")
    print(f"  Tarefa Windows  : {'INSTALADA' if st['windows_task_installed'] else 'NÃO INSTALADA'}")
    print(f"  Arquivo de Log  : {st['log_file']}")
    print("==================================================================")


if __name__ == "__main__":
    action = sys.argv[1].lower() if len(sys.argv) > 1 else "status"
    if action == "install":
        install_windows_tasks()
    elif action == "uninstall":
        uninstall_windows_tasks()
    elif action == "start":
        start_service()
    elif action == "stop":
        stop_service()
    elif action == "restart":
        restart_service()
    else:
        print_status()

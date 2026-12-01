# app/updater.py
r"""
Módulo de Atualização Automática via GitHub — Central de Grade Esportiva (GradeEsportiva).
Inspirado no Monitor_Servicos:
  - Verifica novos commits/versões em CleberSGoncalves/GradeEsportiva (branch main)
  - Aplica atualização via 'git fetch/reset' ou fallback universal via GitHub Zipball
    (funciona mesmo sem Git instalado no servidor)
  - Preserva 100% do banco SQLite (grade_esportiva.db), secrets.json, ldap_config.json,
    fontes aprendidas, logs e PIDs
  - Dispara reinício assíncrono do serviço Windows (porta 8095)
"""
import os
import sys
import json
import base64
import shutil
import zipfile
import ssl
import urllib.request
import subprocess
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, Optional

from app.config import PROJECT_ROOT, APP_VERSION, DATA_DIR
from app.database import get_secret, set_secret, mask_secret
from app.log_manager import get_logger

logger = get_logger("Updater")

VERSION_FILE = PROJECT_ROOT / "version.json"
TOKEN_FILE = PROJECT_ROOT / "github_token.txt"

GITHUB_REPO = os.environ.get("GRADE_GITHUB_REPO", "CleberSGoncalves/GradeEsportiva")
GITHUB_BRANCH = os.environ.get("GRADE_GITHUB_BRANCH", "main")
GITHUB_COMMIT_API = f"https://api.github.com/repos/{GITHUB_REPO}/commits/{GITHUB_BRANCH}"
GITHUB_VERSION_API = f"https://api.github.com/repos/{GITHUB_REPO}/contents/version.json?ref={GITHUB_BRANCH}"
GITHUB_ZIPBALL_URL = f"https://api.github.com/repos/{GITHUB_REPO}/zipball/{GITHUB_BRANCH}"

SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0

PROTECTED_PARTS = {
    ".git",
    ".env",
    "data",
    "logs",
    "grade_esportiva.db",
    "grade_esportiva.db-wal",
    "grade_esportiva.db-shm",
    "secrets.json",
    "ldap_config.json",
    "service.pid",
    "github_token.txt",
    "temp_update.zip",
    "temp_update_extracted",
}


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
        return ctx


def get_github_token() -> str:
    tok = get_secret("github_token", env_var="GITHUB_TOKEN")
    if tok:
        return tok
    if TOKEN_FILE.is_file():
        try:
            t = TOKEN_FILE.read_text(encoding="utf-8").strip()
            if t:
                return t
        except Exception:
            pass
    # Fallback não-invasivo na mesma máquina do Monitor_Servicos
    sibling_tok = PROJECT_ROOT.parent / "Monitor_Servicos" / "github_token.txt"
    if sibling_tok.is_file():
        try:
            t = sibling_tok.read_text(encoding="utf-8").strip()
            if t:
                return t
        except Exception:
            pass
    return ""


def set_github_token(token: str) -> None:
    set_secret("github_token", token)


def get_github_token_masked() -> str:
    return mask_secret(get_github_token())


def _auth_headers() -> Dict[str, str]:
    headers = {
        "User-Agent": "GradeEsportiva-Updater/1.0",
        "Accept": "application/vnd.github.v3+json",
    }
    tok = get_github_token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    return headers


def get_local_version_info() -> Dict[str, Any]:
    git_sha = ""
    git_msg = ""
    try:
        git_sha = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(PROJECT_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
            creationflags=SUBPROCESS_FLAGS,
        ).strip()
        git_msg = subprocess.check_output(
            ["git", "log", "-1", "--pretty=format:%s"],
            cwd=str(PROJECT_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
            creationflags=SUBPROCESS_FLAGS,
        ).strip()
    except Exception:
        pass

    info: Dict[str, Any] = {
        "version": APP_VERSION,
        "commit_sha": git_sha or "local",
        "commit_message": git_msg,
        "repo": GITHUB_REPO,
        "branch": GITHUB_BRANCH,
    }
    if VERSION_FILE.is_file():
        try:
            disk = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
            info.update(disk)
            if git_sha:
                info["commit_sha"] = git_sha
            elif not info.get("commit_sha") or info.get("commit_sha") == "auto":
                info["commit_sha"] = "local"
            if git_msg and not info.get("commit_message"):
                info["commit_message"] = git_msg
        except Exception:
            pass

    ver = str(info.get("version") or APP_VERSION)
    info["version_display"] = ver if ver.startswith("v") else f"v{ver}"
    return info


def _save_local_version(commit_sha: str, version: Optional[str] = None) -> None:
    current = get_local_version_info()
    if version:
        current["version"] = version.lstrip("v")
    current["commit_sha"] = (commit_sha or "local")[:7]
    current["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    current.pop("version_display", None)
    try:
        VERSION_FILE.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        logger.warning(f"Não foi possível atualizar version.json: {exc}")


def _fetch_remote_version_tag(headers: Dict[str, str], ctx: ssl.SSLContext) -> str:
    try:
        req = urllib.request.Request(GITHUB_VERSION_API, headers=headers)
        with urllib.request.urlopen(req, context=ctx, timeout=8) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8"))
                raw_b64 = payload.get("content", "")
                if raw_b64:
                    vdata = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
                    v = str(vdata.get("version") or "").strip()
                    if v:
                        return v if v.startswith("v") else f"v{v}"
    except Exception:
        pass
    return ""


def check_for_updates() -> Dict[str, Any]:
    local_info = get_local_version_info()
    local_sha = local_info.get("commit_sha", "local")
    headers = _auth_headers()
    ctx = _ssl_context()

    try:
        req = urllib.request.Request(GITHUB_COMMIT_API, headers=headers)
        with urllib.request.urlopen(req, context=ctx, timeout=12) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                remote_sha = str(data.get("sha", ""))[:7]
                cinfo = data.get("commit", {})
                message = str(cinfo.get("message", "")).strip().split("\n")[0]
                date_str = str((cinfo.get("author") or {}).get("date", ""))
                author = str((cinfo.get("author") or {}).get("name", ""))
                remote_ver = _fetch_remote_version_tag(headers, ctx) or local_info["version_display"]

                has_update = bool(
                    remote_sha
                    and local_sha
                    and local_sha != "local"
                    and remote_sha.lower() != local_sha.lower()
                ) or (
                    remote_ver
                    and remote_ver != local_info["version_display"]
                )

                return {
                    "success": True,
                    "status": "success",
                    "has_update": has_update,
                    "offline_mode": False,
                    "repo": GITHUB_REPO,
                    "branch": GITHUB_BRANCH,
                    "current_version": local_info["version_display"],
                    "remote_version": remote_ver,
                    "local_commit": local_sha,
                    "remote_commit": remote_sha,
                    "commit_message": message,
                    "commit_date": date_str,
                    "commit_author": author,
                }
    except Exception as exc:
        logger.info(f"Verificação GitHub indisponível (modo local/offline): {exc}")

    return {
        "success": True,
        "status": "offline",
        "has_update": False,
        "offline_mode": True,
        "repo": GITHUB_REPO,
        "branch": GITHUB_BRANCH,
        "current_version": local_info["version_display"],
        "remote_version": local_info["version_display"],
        "local_commit": local_sha,
        "remote_commit": local_sha,
        "commit_message": local_info.get("commit_message") or "Operando na versão local instalada.",
        "commit_date": local_info.get("updated_at") or "",
        "commit_author": "",
        "note": "Não foi possível consultar o GitHub agora (verifique rede/token).",
    }


def apply_update() -> Dict[str, Any]:
    """
    Aplica atualização do GitHub preservando banco SQLite, segredos, LDAP e logs.
    Tenta primeiro via Git; caso contrário baixa e extrai o Zipball do GitHub.
    """
    logger.info(f"Iniciando aplicação de atualização a partir de {GITHUB_REPO} ({GITHUB_BRANCH})...")
    git_bin = shutil.which("git")
    git_env = os.environ.copy()
    git_env["GIT_TERMINAL_PROMPT"] = "0"

    # 1. Tentativa via Git (preserva automaticamente tudo no .gitignore: app/data, app/logs, secrets.json)
    if git_bin and (PROJECT_ROOT / ".git").exists():
        try:
            tok = get_github_token()
            remote_url = f"https://x-access-token:{tok}@github.com/{GITHUB_REPO}.git" if tok else "origin"
            fetch_cmd = ["git", "fetch", remote_url, GITHUB_BRANCH]
            fetch_res = subprocess.run(
                fetch_cmd,
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                errors="replace",
                timeout=25,
                env=git_env,
                creationflags=SUBPROCESS_FLAGS,
            )
            if fetch_res.returncode == 0:
                res = subprocess.run(
                    ["git", "reset", "--hard", "FETCH_HEAD"],
                    cwd=str(PROJECT_ROOT),
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=20,
                    env=git_env,
                    creationflags=SUBPROCESS_FLAGS,
                )
                if res.returncode == 0:
                    new_sha = subprocess.check_output(
                        ["git", "rev-parse", "--short", "HEAD"],
                        cwd=str(PROJECT_ROOT),
                        text=True,
                        errors="replace",
                        creationflags=SUBPROCESS_FLAGS,
                    ).strip()
                    info = get_local_version_info()
                    _save_local_version(new_sha, info.get("version"))
                    logger.info(f"Atualização aplicada via Git para {info['version_display']} (commit {new_sha}).")
                    return {
                        "success": True,
                        "status": "success",
                        "method": "git",
                        "version": info["version_display"],
                        "commit_sha": new_sha,
                        "message": f"Atualizado via Git para {info['version_display']} (commit {new_sha})!",
                    }
        except Exception as git_err:
            logger.warning(f"Atualização via Git falhou ({git_err}); usando fallback Zipball GitHub...")

    # 2. Fallback Universal via Zipball (sem dependência de Git na máquina servidor)
    temp_zip = PROJECT_ROOT / "temp_update.zip"
    temp_extract = PROJECT_ROOT / "temp_update_extracted"
    try:
        req = urllib.request.Request(GITHUB_ZIPBALL_URL, headers=_auth_headers())
        with urllib.request.urlopen(req, context=_ssl_context(), timeout=35) as resp, open(temp_zip, "wb") as out_f:
            shutil.copyfileobj(resp, out_f)

        if temp_extract.exists():
            shutil.rmtree(temp_extract, ignore_errors=True)

        with zipfile.ZipFile(temp_zip, "r") as zf:
            zf.extractall(temp_extract)

        source_dir = next((p for p in temp_extract.iterdir() if p.is_dir()), None)
        if not source_dir:
            return {"success": False, "status": "error", "error": "Pacote ZIP do GitHub inválido."}

        updated_files = 0
        for src in source_dir.rglob("*"):
            rel = src.relative_to(source_dir)
            if any(part in PROTECTED_PARTS for part in rel.parts):
                continue
            dst = PROJECT_ROOT / rel
            if src.is_dir():
                dst.mkdir(parents=True, exist_ok=True)
            else:
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    updated_files += 1
                except Exception as cerr:
                    logger.warning(f"Não foi possível sobrescrever {dst}: {cerr}")

        temp_zip.unlink(missing_ok=True)
        shutil.rmtree(temp_extract, ignore_errors=True)

        chk = check_for_updates()
        remote_sha = chk.get("remote_commit", "updated")
        remote_ver = chk.get("remote_version", "")
        _save_local_version(remote_sha, remote_ver or None)

        logger.info(f"Atualização aplicada via Zipball ({updated_files} arquivos, commit {remote_sha}).")
        return {
            "success": True,
            "status": "success",
            "method": "zipball",
            "version": remote_ver or get_local_version_info()["version_display"],
            "commit_sha": remote_sha,
            "updated_files": updated_files,
            "message": f"Atualização aplicada com sucesso ({updated_files} arquivos, commit {remote_sha})!",
        }
    except Exception as exc:
        temp_zip.unlink(missing_ok=True)
        shutil.rmtree(temp_extract, ignore_errors=True)
        logger.error(f"Erro ao aplicar atualização via Zipball: {exc}")
        return {"success": False, "status": "error", "error": f"Falha na atualização: {exc}"}


def trigger_service_restart_async() -> None:
    """Dispara reinicialização assíncrona desacoplada do serviço Windows para carregar a nova versão."""
    script_path = PROJECT_ROOT / "app" / "service_manager.py"
    py_exe = Path(sys.executable).parent / "python.exe"
    exe_str = str(py_exe) if py_exe.exists() else sys.executable
    flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) | SUBPROCESS_FLAGS
    log_path = DATA_DIR / "updater_restart.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_f = open(log_path, "a", encoding="utf-8")
    subprocess.Popen(
        [exe_str, str(script_path), "restart"],
        cwd=str(PROJECT_ROOT),
        creationflags=flags,
        stdout=log_f,
        stderr=log_f,
        stdin=subprocess.DEVNULL,
        close_fds=True,
    )
    logger.info("Reinicialização assíncrona do serviço GradeEsportiva disparada.")

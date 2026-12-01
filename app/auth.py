# app/auth.py
"""
Sistema de Autenticação Híbrida (Local + Active Directory LDAP), Sessões e RBAC.
Perfis: admin, operador, visualizador.
"""
import hashlib
import hmac
import secrets
import time
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple

from app.config import DEFAULT_ADMIN_USER, DEFAULT_ADMIN_PASS
from app.database import get_conn
from app.ldap_manager import (
    authenticate_ldap_user, get_ldap_config, is_configured_ldap_admin, normalize_admin_users_list,
)
from app.log_manager import get_logger

logger = get_logger("Auth")

VALID_ROLES = ("admin", "operador", "visualizador")


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000)
    return f"{salt}:{dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, dk_hex = stored_hash.split(":")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000)
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def ensure_default_admin() -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (DEFAULT_ADMIN_USER,)).fetchone()
        if not row:
            conn.execute(
                """INSERT INTO users (username, password_hash, full_name, email, role, auth_type, is_active, created_at)
                   VALUES (?, ?, ?, ?, 'admin', 'local', 1, ?)""",
                (DEFAULT_ADMIN_USER, hash_password(DEFAULT_ADMIN_PASS), "Administrador Grade Esportiva", "suporte@ibope.com", now),
            )


def authenticate_user(username: str, password: str) -> Optional[Dict[str, Any]]:
    if not username or not password:
        return None
    clean_user = username.strip().lower()
    base_user = clean_user.split("@")[0].split("\\")[-1].strip()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with get_conn() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE (LOWER(username) = ? OR LOWER(username) = ?) AND is_active = 1",
            (clean_user, base_user),
        ).fetchone()

        if user:
            if user["auth_type"] == "local":
                if verify_password(password, user["password_hash"]):
                    conn.execute("UPDATE users SET last_login = ? WHERE id = ?", (now, user["id"]))
                    logger.info(f"Login local efetuado: {user['username']} ({user['role']})")
                    return dict(user)
            elif user["auth_type"] == "ldap":
                if authenticate_ldap_user(clean_user, password) or authenticate_ldap_user(base_user, password):
                    new_role = "admin" if is_configured_ldap_admin(user["username"]) else user["role"]
                    conn.execute("UPDATE users SET last_login = ?, role = ? WHERE id = ?", (now, new_role, user["id"]))
                    updated_u = dict(user)
                    updated_u["role"] = new_role
                    return updated_u

    # Tentativa direta no Active Directory corporativo com auto-provisionamento
    ldap_cfg = get_ldap_config(mask_password=False)
    if ldap_cfg.get("is_active", True):
        ldap_info = authenticate_ldap_user(clean_user, password) or authenticate_ldap_user(base_user, password)
        if ldap_info and ldap_cfg.get("auto_create_users", True):
            effective = ldap_info.get("username", base_user)
            if is_configured_ldap_admin(effective):
                default_role = "admin"
            else:
                default_role = ldap_cfg.get("default_role", "operador")
                if default_role not in VALID_ROLES:
                    default_role = "operador"
            with get_conn() as conn:
                conn.execute(
                    """INSERT INTO users (username, password_hash, full_name, email, role, auth_type, is_active, created_at, last_login)
                       VALUES (?, 'LDAP_AUTH', ?, ?, ?, 'ldap', 1, ?, ?)
                       ON CONFLICT(username) DO UPDATE SET
                         full_name=excluded.full_name,
                         email=excluded.email,
                         role=CASE WHEN excluded.role = 'admin' THEN 'admin' ELSE users.role END,
                         last_login=excluded.last_login""",
                    (effective, ldap_info.get("full_name", effective.title()), ldap_info.get("email", f"{effective}@ibope.com"), default_role, now, now),
                )
                created = conn.execute("SELECT * FROM users WHERE username = ?", (effective,)).fetchone()
                if created and created["is_active"]:
                    return dict(created)

    logger.warning(f"Tentativa de login recusada para usuário '{clean_user}'.")
    return None


def create_session(username: str, role: str, ttl_hours: int = 24) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = time.time() + (ttl_hours * 3600)
    with get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
        conn.execute(
            "INSERT INTO sessions (token, username, role, expires_at) VALUES (?, ?, ?, ?)",
            (token, username, role, expires_at),
        )
    return token


def revoke_session(token: str) -> None:
    if not token:
        return
    with get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def validate_session(token: str) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    with get_conn() as conn:
        row = conn.execute(
            """SELECT s.token, s.username, COALESCE(u.role, s.role) AS role, s.expires_at,
                      u.full_name, u.email, u.auth_type, u.is_active
               FROM sessions s
               LEFT JOIN users u ON LOWER(u.username) = LOWER(s.username)
               WHERE s.token = ? AND s.expires_at > ?""",
            (token, time.time()),
        ).fetchone()
        if not row:
            return None
        res = dict(row)
        if res.get("is_active") == 0:
            return None
        res["full_name"] = res.get("full_name") or res["username"]
        return res


def list_users() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, username, full_name, email, role, auth_type, is_active, created_at, last_login FROM users ORDER BY id ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def create_user(username: str, full_name: str, email: str, role: str, auth_type: str = "ldap", password: str = "") -> Dict[str, Any]:
    uname = username.strip().lower().split("@")[0].split("\\")[-1]
    if not uname:
        raise ValueError("Nome de usuário inválido.")
    if role not in VALID_ROLES:
        raise ValueError(f"Perfil inválido. Use: {', '.join(VALID_ROLES)}")
    if auth_type not in ("local", "ldap"):
        raise ValueError("auth_type deve ser 'local' ou 'ldap'.")
    if auth_type == "local" and len(password) < 4:
        raise ValueError("Usuário local exige senha com pelo menos 4 caracteres.")

    pw_hash = hash_password(password) if auth_type == "local" else "LDAP_AUTH"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        if auth_type == "ldap":
            # Upsert inteligente para AD: se o usuário já fez login antes como operador, promove/atualiza imediatamente
            conn.execute(
                """INSERT INTO users (username, password_hash, full_name, email, role, auth_type, is_active, created_at)
                   VALUES (?, 'LDAP_AUTH', ?, ?, ?, 'ldap', 1, ?)
                   ON CONFLICT(username) DO UPDATE SET
                     full_name=CASE WHEN excluded.full_name != '' THEN excluded.full_name ELSE users.full_name END,
                     email=CASE WHEN excluded.email != '' THEN excluded.email ELSE users.email END,
                     role=excluded.role,
                     is_active=1""",
                (uname, full_name.strip() or uname.title(), email.strip(), role, now),
            )
            conn.execute("UPDATE sessions SET role = ? WHERE LOWER(username) = LOWER(?)", (role, uname))
        else:
            conn.execute(
                """INSERT INTO users (username, password_hash, full_name, email, role, auth_type, is_active, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
                (uname, pw_hash, full_name.strip() or uname.title(), email.strip(), role, auth_type, now),
            )
        row = conn.execute(
            "SELECT id, username, full_name, email, role, auth_type, is_active, created_at, last_login FROM users WHERE username = ?",
            (uname,),
        ).fetchone()
        logger.info(f"Usuário salvo/promovido: {uname} ({auth_type}/{role})")
        return dict(row)


def sync_configured_ldap_admins() -> int:
    """Promove automaticamente para admin todos os usuários já cadastrados que estejam na lista admin_users do LDAP."""
    cfg = get_ldap_config(mask_password=False)
    admins = normalize_admin_users_list(cfg.get("admin_users", []))
    if not admins:
        return 0
    promoted = 0
    with get_conn() as conn:
        for uname in admins:
            cur = conn.execute("UPDATE users SET role = 'admin', is_active = 1 WHERE LOWER(username) = LOWER(?)", (uname,))
            conn.execute("UPDATE sessions SET role = 'admin' WHERE LOWER(username) = LOWER(?)", (uname,))
            promoted += cur.rowcount
    return promoted


def delete_user(user_id: int, actor_username: str) -> Tuple[bool, str]:
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not existing:
            return False, "Usuário não encontrado."
        if existing["username"].lower() == (actor_username or "").lower():
            return False, "Você não pode excluir sua própria conta conectada."
        conn.execute("DELETE FROM sessions WHERE LOWER(username) = LOWER(?)", (existing["username"],))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        logger.info(f"Usuário '{existing['username']}' excluído por {actor_username}.")
        return True, "Usuário removido com sucesso."


def update_user(user_id: int, role: Optional[str] = None, is_active: Optional[bool] = None, new_password: Optional[str] = None) -> bool:
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not existing:
            return False
        eff_role = role if role in VALID_ROLES else existing["role"]
        eff_active = (1 if is_active else 0) if is_active is not None else existing["is_active"]
        if new_password and len(new_password) >= 4 and existing["auth_type"] == "local":
            conn.execute(
                "UPDATE users SET role = ?, is_active = ?, password_hash = ? WHERE id = ?",
                (eff_role, eff_active, hash_password(new_password), user_id),
            )
        else:
            conn.execute(
                "UPDATE users SET role = ?, is_active = ? WHERE id = ?",
                (eff_role, eff_active, user_id),
            )
        conn.execute("UPDATE sessions SET role = ? WHERE LOWER(username) = LOWER(?)", (eff_role, existing["username"]))
        if eff_active == 0:
            conn.execute("DELETE FROM sessions WHERE LOWER(username) = LOWER(?)", (existing["username"],))
        return True

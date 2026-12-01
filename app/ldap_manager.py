# app/ldap_manager.py
"""
Gerenciamento de Integração com Active Directory / LDAP Corporativo (Grupo IBOPE).
Mesmo padrão consolidado do Monitor_Servicos: suporta Bind via ldap3, normalização
UPN / sAMAccountName / DOMAIN\\user, teste de conectividade e busca no diretório.
"""
import json
from typing import Dict, Any, List, Optional

from app.config import DATA_DIR, LDAP_CONFIG_FILE
from app.log_manager import get_logger

logger = get_logger("LDAP")

DEFAULT_LDAP_CONFIG: Dict[str, Any] = {
    "name": "grupoibope.corp",
    "server": "10.1.0.1",
    "port": 389,
    "use_ssl": False,
    "bind_user": "usr.media.dna@grupoibope",
    "bind_password": "",
    "base_dn": "OU=Users Accounts,OU=KIM Users,DC=grupoibope,DC=corp",
    "search_filter": "(&(objectCategory=person)(objectClass=user)(|(sAMAccountName=*{q}*)(cn=*{q}*)(displayName=*{q}*)(mail=*{q}*)))",
    "timeout_sec": 5,
    "user_attr": "sAMAccountName",
    "first_name_attr": "givenName",
    "last_name_attr": "sn",
    "email_attr": "mail",
    "auto_create_users": True,
    "default_role": "operador",
    "admin_users": [],
    "is_active": True,
}


def normalize_admin_users_list(raw: Any) -> List[str]:
    if isinstance(raw, str):
        items = [x.strip().lower() for x in raw.replace(";", ",").split(",")]
    elif isinstance(raw, list):
        items = [str(x).strip().lower() for x in raw]
    else:
        items = []
    out = []
    for it in items:
        clean = it.split("@")[0].split("\\")[-1].strip()
        if clean and clean not in out:
            out.append(clean)
    return out


def is_configured_ldap_admin(username: str) -> bool:
    if not username:
        return False
    base = username.strip().lower().split("@")[0].split("\\")[-1].strip()
    cfg = get_ldap_config(mask_password=False)
    admins = normalize_admin_users_list(cfg.get("admin_users", []))
    return base in admins


def get_ldap_config(mask_password: bool = True) -> Dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg = dict(DEFAULT_LDAP_CONFIG)
    if LDAP_CONFIG_FILE.exists():
        try:
            saved = json.loads(LDAP_CONFIG_FILE.read_text(encoding="utf-8"))
            cfg.update(saved)
        except Exception as exc:
            logger.warning(f"Erro ao ler ldap_config.json: {exc}")
    else:
        try:
            LDAP_CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    result = dict(cfg)
    if mask_password and result.get("bind_password"):
        result["bind_password"] = "********"
    return result


def save_ldap_config(new_config: Dict[str, Any]) -> bool:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    current = get_ldap_config(mask_password=False)
    if new_config.get("bind_password") == "********":
        new_config = dict(new_config)
        new_config["bind_password"] = current.get("bind_password", "")
    if "admin_users" in new_config:
        new_config = dict(new_config)
        new_config["admin_users"] = normalize_admin_users_list(new_config.get("admin_users"))
    current.update(new_config)
    try:
        LDAP_CONFIG_FILE.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info(f"Configuração LDAP atualizada (servidor={current.get('server')}:{current.get('port')}).")
        return True
    except Exception as exc:
        logger.error(f"Erro ao salvar ldap_config.json: {exc}")
        return False


def test_ldap_connection(test_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = get_ldap_config(mask_password=False)
    if test_cfg:
        merged = dict(test_cfg)
        if merged.get("bind_password") == "********":
            merged["bind_password"] = cfg.get("bind_password", "")
        cfg.update(merged)

    server_host = cfg.get("server", "10.1.0.1")
    port = int(cfg.get("port", 389))
    use_ssl = bool(cfg.get("use_ssl", False))
    timeout = int(cfg.get("timeout_sec", 5))
    bind_user = cfg.get("bind_user", "")
    bind_password = cfg.get("bind_password", "")

    try:
        import ldap3
    except ImportError:
        return {"success": False, "error": "Biblioteca 'ldap3' não instalada. Execute: pip install ldap3"}

    try:
        server = ldap3.Server(server_host, port=port, use_ssl=use_ssl, get_info=ldap3.NONE, connect_timeout=timeout)
        if bind_user and bind_password:
            conn = ldap3.Connection(server, user=bind_user, password=bind_password, auto_bind=True, receive_timeout=timeout)
            if conn.bound:
                conn.unbind()
                return {
                    "success": True,
                    "message": f"Conexão com {cfg.get('name', 'AD')} ({server_host}:{port}) e Bind autenticados com sucesso!",
                }
            return {"success": False, "error": f"Falha de autenticação do Bind User '{bind_user}'."}
        else:
            conn = ldap3.Connection(server, receive_timeout=timeout)
            if conn.open():
                conn.unbind()
                return {
                    "success": True,
                    "message": f"Servidor {server_host}:{port} acessível na rede! (Bind User/Senha não preenchidos).",
                }
            return {"success": False, "error": f"Porta {port} em {server_host} não respondeu."}
    except Exception as exc:
        msg = str(exc)
        if "timed out" in msg.lower() or "timeout" in msg.lower():
            msg = f"Timeout ({timeout}s) ao conectar em {server_host}:{port}. Verifique VPN/rede interna."
        logger.warning(f"Teste LDAP falhou: {msg}")
        return {"success": False, "error": f"Erro de conexão LDAP: {msg}"}


def _build_login_candidates(username: str, domain_name: str) -> List[str]:
    clean = username.strip()
    base = clean.split("@")[0].split("\\")[-1].strip()
    short_dom = domain_name.split(".")[0].upper() if domain_name else "GRUPOIBOPE"
    candidates = []
    for c in (clean, f"{base}@{domain_name}", f"{base}@{short_dom.lower()}", f"{short_dom}\\{base}", f"{base}@ibope.com"):
        if c and c not in candidates:
            candidates.append(c)
    return candidates


def authenticate_ldap_user(username: str, password: str) -> Optional[Dict[str, Any]]:
    if not username or not password:
        return None
    cfg = get_ldap_config(mask_password=False)
    if not cfg.get("is_active", True):
        return None

    try:
        import ldap3
    except ImportError:
        return None

    server_host = cfg.get("server", "10.1.0.1")
    port = int(cfg.get("port", 389))
    use_ssl = bool(cfg.get("use_ssl", False))
    timeout = int(cfg.get("timeout_sec", 5))
    domain_name = cfg.get("name", "grupoibope.corp")
    base_user = username.strip().lower().split("@")[0].split("\\")[-1].strip()

    try:
        server = ldap3.Server(server_host, port=port, use_ssl=use_ssl, connect_timeout=timeout)
    except Exception:
        return None

    for candidate in _build_login_candidates(username, domain_name):
        try:
            conn = ldap3.Connection(server, user=candidate, password=password, auto_bind=True, receive_timeout=timeout)
            if conn.bound:
                full_name = base_user.replace(".", " ").title()
                email = f"{base_user}@ibope.com"
                try:
                    base_dn = cfg.get("base_dn", "")
                    user_attr = cfg.get("user_attr", "sAMAccountName")
                    email_attr = cfg.get("email_attr", "mail")
                    if base_dn:
                        conn.search(
                            search_base=base_dn,
                            search_filter=f"({user_attr}={base_user})",
                            attributes=["displayName", "cn", email_attr, cfg.get("first_name_attr", "givenName"), cfg.get("last_name_attr", "sn")],
                            size_limit=1,
                        )
                        if conn.entries:
                            entry = conn.entries[0]
                            dn_val = str(getattr(entry, "displayName", "") or getattr(entry, "cn", "") or "").strip()
                            if dn_val and dn_val != "[]":
                                full_name = dn_val
                            em_val = str(getattr(entry, email_attr, "") or "").strip()
                            if em_val and "@" in em_val:
                                email = em_val
                except Exception:
                    pass
                conn.unbind()
                logger.info(f"Autenticação AD/LDAP bem-sucedida para '{base_user}' via '{candidate}'.")
                return {"username": base_user, "full_name": full_name, "email": email, "auth_type": "ldap"}
        except Exception:
            continue
    return None


def search_ldap_directory(query: str) -> List[Dict[str, str]]:
    q = (query or "").strip()
    if not q:
        return []
    cfg = get_ldap_config(mask_password=False)
    results: List[Dict[str, str]] = []
    try:
        import ldap3
        server = ldap3.Server(
            cfg.get("server", "10.1.0.1"),
            port=int(cfg.get("port", 389)),
            use_ssl=bool(cfg.get("use_ssl", False)),
            connect_timeout=int(cfg.get("timeout_sec", 4)),
        )
        conn = ldap3.Connection(
            server,
            user=cfg.get("bind_user", ""),
            password=cfg.get("bind_password", ""),
            auto_bind=True,
            receive_timeout=4,
        )
        if conn.bound:
            user_attr = cfg.get("user_attr", "sAMAccountName")
            email_attr = cfg.get("email_attr", "mail")
            safe_q = q.replace("(", "").replace(")", "").replace("*", "")
            sfilter = f"(&(objectCategory=person)(objectClass=user)(|({user_attr}=*{safe_q}*)(cn=*{safe_q}*)(displayName=*{safe_q}*)({email_attr}=*{safe_q}*)))"
            conn.search(
                search_base=cfg.get("base_dn", ""),
                search_filter=sfilter,
                attributes=[user_attr, "displayName", "cn", email_attr, "department"],
                size_limit=15,
            )
            for entry in conn.entries:
                uname = str(getattr(entry, user_attr, "") or "").strip().lower()
                if not uname:
                    continue
                results.append({
                    "username": uname,
                    "full_name": str(getattr(entry, "displayName", "") or getattr(entry, "cn", "") or uname).strip(),
                    "email": str(getattr(entry, email_attr, "") or f"{uname}@ibope.com").strip(),
                    "department": str(getattr(entry, "department", "") or cfg.get("name", "AD")).strip(),
                })
            conn.unbind()
    except Exception as exc:
        logger.warning(f"Busca LDAP indisponível (fallback pré-cadastro): {exc}")

    if not results:
        q_clean = q.lower().split("@")[0].split("\\")[-1]
        results.append({
            "username": q_clean,
            "full_name": q_clean.replace(".", " ").title(),
            "email": f"{q_clean}@ibope.com",
            "department": f"Pré-cadastro AD ({cfg.get('name', 'grupoibope.corp')})",
        })
    return results

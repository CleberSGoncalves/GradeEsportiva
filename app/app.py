# app/app.py
"""
Servidor Web FastAPI — Central de Grade Esportiva (GradeEsportiva).
Dashboard corporativo inspirado no Monitor_Servicos com:
  - Login Active Directory (LDAP) + contingência local + RBAC
  - Coleta oficial multi-fonte (YouTube API v3, CBF/DCO, EPG Globo/ESPN)
  - Site Learner Studio (aprendizado inteligente de novos sites oficiais)
  - Exportação Excel canônica (download filtrado ou Append seguro em Pasta1.xlsx)
  - Central de Logs em tempo real + Histórico de execuções
  - Configurações completas (Headless ON por padrão e alternável, agendamento 09:00, LDAP, APIs, Prefixos)
"""
import re
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Optional
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, Header, Query, Request, UploadFile, File, Form
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, FileResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from pydantic import BaseModel

from app.config import (
    APP_DIR, APP_TITLE, APP_VERSION, PORT, LOG_FILE, TIMEZONE_NAME,
    CANONICAL_COLUMNS, load_version_info,
)
from app.database import (
    init_database, get_conn, get_all_settings, update_settings, mask_secret, record_event_audit,
)
from app.auth import (
    ensure_default_admin, authenticate_user, create_session, revoke_session,
    validate_session, list_users, create_user, update_user, delete_user, sync_configured_ldap_admins,
)
from app.ldap_manager import (
    get_ldap_config, save_ldap_config, test_ldap_connection, search_ldap_directory,
)
from app.normalizer import normalize_event_record, is_editorial_or_non_match_title
from app.collectors.epg_collector import is_valid_brazil_broadcaster
from app.excel_exporter import (
    build_canonical_workbook_bytes, append_events_to_file,
    append_events_to_bytes, validate_master_excel_path, import_events_from_excel_bytes,
)
from app.gemini_client import (
    set_gemini_key, test_gemini_connection, get_ai_usage_summary,
)
from app.collectors.base import get_live_browser_frame
from app.collectors.youtube_collector import (
    get_youtube_api_key, set_youtube_api_key, test_youtube_api_key,
)
from app.collectors.orchestrator import (
    start_collection_async, run_collection_sync, get_live_job_status, default_target_date_iso,
)
from app.site_learner import learn_site, OFFICIAL_SITE_TEMPLATES
from app.source_discovery import (
    list_discovered_sources, get_discovery_status, run_source_discovery_sync,
    start_source_discovery_async, approve_discovered_source, reject_discovered_source,
)
from app.scheduler_service import start_scheduler, stop_scheduler, reconfigure_scheduler, get_scheduler_status
from app.log_manager import setup_logging, get_logger, read_logs, clear_logs
from app.updater import (
    get_local_version_info, check_for_updates, apply_update,
    schedule_delayed_restart, get_github_token, set_github_token, get_github_token_masked,
)

BRT = ZoneInfo(TIMEZONE_NAME)
setup_logging()
logger = get_logger("API")


@asynccontextmanager
async def lifespan(application: FastAPI):
    init_database()
    ensure_default_admin()
    start_scheduler()
    logger.info(f"{APP_TITLE} v{APP_VERSION} iniciado na porta {PORT}.")
    yield
    stop_scheduler()
    logger.info(f"{APP_TITLE} encerrado.")


app = FastAPI(title=APP_TITLE, version=APP_VERSION, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept"],
)
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    elif request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"Exceção não tratada em {request.url.path}: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"success": False, "detail": "Erro interno ao processar a solicitação. Consulte a aba de Logs."},
    )


# --- Dependências de Autenticação / RBAC ---

def _extract_token(authorization: Optional[str], token_query: Optional[str] = None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    if token_query:
        return token_query.strip()
    return ""


def get_current_user(
    authorization: Optional[str] = Header(default=None),
    token: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    tok = _extract_token(authorization, token)
    sess = validate_session(tok)
    if not sess:
        raise HTTPException(status_code=401, detail="Sessão expirada ou não autenticada.")
    return sess


def require_operator(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if user.get("role") not in ("admin", "operador"):
        raise HTTPException(status_code=403, detail="Permissão insuficiente. Requer perfil Operador ou Administrador.")
    return user


def require_admin(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a Administradores.")
    return user


# --- Modelos Pydantic ---

class LoginRequest(BaseModel):
    username: str
    password: str


class EventPayload(BaseModel):
    event_date: str
    broadcaster: str
    event_time: str = "00:00"
    home_team: str
    away_team: str = ""
    championship: str
    source_name: str = "Cadastro Manual"
    source_url: str = ""
    is_reviewed: bool = True


class CollectRunRequest(BaseModel):
    target_date: Optional[str] = None
    target_date_end: Optional[str] = None
    source_slugs: Optional[List[str]] = None
    sync: bool = False


class BulkEventsRequest(BaseModel):
    action: str  # mark_reviewed | mark_pending | update_fields | delete
    ids: List[int]
    broadcaster: Optional[str] = None
    championship: Optional[str] = None
    prefix_code: Optional[str] = None


class InlineEventPatchRequest(BaseModel):
    field: str
    value: Any


class SiteLearnRequest(BaseModel):
    url: str
    user_instruction: str = ""
    default_broadcaster: str = ""
    default_prefix: str = ""
    force_visible: bool = False
    feedback: str = ""
    previous_recipe: Optional[Dict[str, Any]] = None


class SiteSaveRequest(BaseModel):
    name: str
    url: str
    default_broadcaster: str = ""
    default_prefix: str = ""
    description: str = ""
    user_instruction: str = ""
    recipe: Dict[str, Any]
    import_preview_events: Optional[List[Dict[str, Any]]] = None
    source_id: Optional[int] = None


class SourceUpdateRequest(BaseModel):
    name: Optional[str] = None
    url: Optional[str] = None
    is_active: Optional[bool] = None
    default_broadcaster: Optional[str] = None
    default_prefix: Optional[str] = None
    description: Optional[str] = None
    recipe: Optional[Dict[str, Any]] = None


class YouTubeChannelRequest(BaseModel):
    channel_id: str
    name: str
    broadcaster: str
    default_prefix: str = ""
    is_active: bool = True


class PrefixRequest(BaseModel):
    code: str
    modality: str
    color: str = "#3b82f6"
    is_individual: bool = False
    examples: str = ""
    keywords: str = ""


class AliasRequest(BaseModel):
    alias: str
    canonical: str


class UserCreateRequest(BaseModel):
    username: str
    full_name: str = ""
    email: str = ""
    role: str = "operador"
    auth_type: str = "ldap"
    password: str = ""


class UserUpdateRequest(BaseModel):
    role: Optional[str] = None
    is_active: Optional[bool] = None
    new_password: Optional[str] = None


# --- Health & Info ---

@app.get("/api/health")
def api_health():
    info = get_local_version_info()
    return {
        "status": "ok",
        "service": "GradeEsportiva",
        "version": info.get("version", APP_VERSION),
        "version_display": info.get("version_display", f"v{APP_VERSION}"),
        "commit_sha": info.get("commit_sha", "local"),
        "port": PORT,
        "timestamp": datetime.now(BRT).isoformat(),
        "scheduler": get_scheduler_status(),
    }


@app.get("/api/system/version")
def api_system_version():
    return {"success": True, **get_local_version_info()}


@app.get("/api/system/check-update")
def api_system_check_update(user: Dict[str, Any] = Depends(get_current_user)):
    return check_for_updates()


@app.post("/api/system/apply-update")
@app.post("/api/system/update")
def api_system_apply_update(user: Dict[str, Any] = Depends(require_admin)):
    res = apply_update()
    if not res.get("success"):
        raise HTTPException(status_code=500, detail=res.get("error", "Falha ao aplicar atualização."))
    logger.info(f"Atualização disparada via Dashboard por {user['username']}: {res.get('message')}")
    try:
        # Espelho exato do Monitor_Servicos: atraso de 2.5s para o HTTP 200 chegar ao navegador remoto antes do restart
        schedule_delayed_restart(2.5)
        res["restarting"] = True
        res["message"] = (res.get("message") or "Atualização aplicada!") + " Reiniciando o serviço automaticamente..."
    except Exception as exc:
        logger.warning(f"Não foi possível agendar reinício automático: {exc}")
        res["restarting"] = False
    return res


# --- Autenticação ---

@app.post("/api/auth/login")
def api_login(req: LoginRequest):
    user = authenticate_user(req.username, req.password)
    if not user:
        raise HTTPException(status_code=401, detail="Usuário ou senha inválidos (AD / Local).")
    token = create_session(user["username"], user["role"])
    return {
        "success": True,
        "token": token,
        "user": {
            "username": user["username"],
            "full_name": user["full_name"],
            "email": user.get("email", ""),
            "role": user["role"],
            "auth_type": user["auth_type"],
        },
    }


@app.post("/api/auth/logout")
def api_logout(authorization: Optional[str] = Header(default=None)):
    tok = _extract_token(authorization)
    revoke_session(tok)
    return {"success": True}


@app.get("/api/auth/me")
def api_me(user: Dict[str, Any] = Depends(get_current_user)):
    return {
        "success": True,
        "user": {
            "username": user["username"],
            "full_name": user["full_name"],
            "email": user.get("email", ""),
            "role": user["role"],
            "auth_type": user.get("auth_type", "local"),
        },
        "version": get_local_version_info(),
    }


# --- Consulta Auxiliar de Eventos Filtrados ---

ALLOWED_SORT_COLUMNS = {
    "event_date": "event_date_iso",
    "broadcaster": "LOWER(broadcaster)",
    "event_time": "event_time",
    "home_team": "LOWER(home_team)",
    "away_team": "LOWER(away_team)",
    "championship": "LOWER(championship)",
    "source_name": "LOWER(source_name)",
}


def _query_events(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    broadcaster: Optional[str] = None,
    prefix: Optional[str] = None,
    championship: Optional[str] = None,
    source: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 500,
    offset: int = 0,
    sort_by: Optional[str] = None,
    sort_dir: Optional[str] = None,
    col_date: Optional[str] = None,
    col_broadcaster: Optional[str] = None,
    col_time: Optional[str] = None,
    col_home: Optional[str] = None,
    col_away: Optional[str] = None,
    col_championship: Optional[str] = None,
    col_source: Optional[str] = None,
    only_pending: bool = False,
) -> Dict[str, Any]:
    clauses = ["1=1"]
    params: List[Any] = []

    if date_from:
        clauses.append("event_date_iso >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("event_date_iso <= ?")
        params.append(date_to)
    if broadcaster and broadcaster != "ALL":
        clauses.append("broadcaster = ?")
        params.append(broadcaster)
    if prefix and prefix != "ALL":
        clauses.append("prefix_code = ?")
        params.append(prefix.upper())
    if championship and championship != "ALL":
        clauses.append("championship LIKE ?")
        params.append(f"%{championship}%")
    if source and source != "ALL":
        clauses.append("(source_slug = ? OR source_name = ?)")
        params.extend([source, source])
    if search:
        q = f"%{search.strip()}%"
        clauses.append("(home_team LIKE ? OR away_team LIKE ? OR championship LIKE ? OR broadcaster LIKE ? OR raw_title LIKE ?)")
        params.extend([q, q, q, q, q])

    # Filtros dedicados por coluna do grid
    if col_date and col_date.strip():
        clauses.append("(event_date LIKE ? OR event_date_iso LIKE ?)")
        v = f"%{col_date.strip()}%"
        params.extend([v, v])
    if col_broadcaster and col_broadcaster.strip():
        clauses.append("broadcaster LIKE ?")
        params.append(f"%{col_broadcaster.strip()}%")
    if col_time and col_time.strip():
        clauses.append("event_time LIKE ?")
        params.append(f"%{col_time.strip()}%")
    if col_home and col_home.strip():
        clauses.append("home_team LIKE ?")
        params.append(f"%{col_home.strip()}%")
    if col_away and col_away.strip():
        av = col_away.strip().lower()
        if av in ("-", "—", "vazio"):
            clauses.append("(away_team IS NULL OR TRIM(away_team) = '')")
        else:
            clauses.append("away_team LIKE ?")
            params.append(f"%{col_away.strip()}%")
    if col_championship and col_championship.strip():
        clauses.append("championship LIKE ?")
        params.append(f"%{col_championship.strip()}%")
    if col_source and col_source.strip():
        clauses.append("(source_name LIKE ? OR source_slug LIKE ?)")
        sv = f"%{col_source.strip()}%"
        params.extend([sv, sv])
    if only_pending:
        clauses.append("is_reviewed = 0")

    direction = "DESC" if (sort_dir or "").lower() == "desc" else "ASC"
    if sort_by and sort_by in ALLOWED_SORT_COLUMNS:
        order_sql = f"{ALLOWED_SORT_COLUMNS[sort_by]} {direction}, event_date_iso DESC, event_time ASC"
    else:
        order_sql = "event_date_iso DESC, event_time ASC, broadcaster ASC"

    where_sql = " AND ".join(clauses)
    with get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM events WHERE {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"""SELECT * FROM events WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?""",
            params + [limit, offset],
        ).fetchall()
    return {"total": total, "events": [dict(r) for r in rows]}


# --- Dashboard & Analytics ---

@app.get("/api/dashboard/summary")
def api_dashboard_summary(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    user: Dict[str, Any] = Depends(get_current_user),
):
    d_default = default_target_date_iso()
    df = date_from or d_default
    dt = date_to or df

    with get_conn() as conn:
        # Eventos no período
        ev_rows = conn.execute(
            "SELECT * FROM events WHERE event_date_iso >= ? AND event_date_iso <= ?",
            (df, dt),
        ).fetchall()
        events = [dict(r) for r in ev_rows]

        # Contagem total na base
        total_db = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

        # Saúde das fontes
        src_rows = conn.execute("SELECT * FROM sources ORDER BY id ASC").fetchall()
        sources = [dict(r) for r in src_rows]
        active_sources = [s for s in sources if s["is_active"]]
        ok_sources = [s for s in active_sources if s["last_status"] in ("ok", "never")]

        # Últimos jobs e total de duplicatas bloqueadas
        last_job_row = conn.execute("SELECT * FROM collection_jobs ORDER BY id DESC LIMIT 1").fetchone()
        dup_sum = conn.execute("SELECT COALESCE(SUM(duplicates_skipped), 0) FROM collection_jobs").fetchone()[0]

        # Cores dos prefixos
        pref_rows = conn.execute("SELECT code, modality, color FROM prefix_dictionary").fetchall()
        pref_meta = {r["code"]: {"modality": r["modality"], "color": r["color"]} for r in pref_rows}

        # Volume diário últimos 14 dias
        since_14 = (datetime.now(BRT) - timedelta(days=13)).strftime("%Y-%m-%d")
        daily_rows = conn.execute(
            """SELECT event_date_iso, event_date, COUNT(*) as cnt
               FROM events WHERE event_date_iso >= ?
               GROUP BY event_date_iso ORDER BY event_date_iso ASC""",
            (since_14,),
        ).fetchall()

        # Listas distintas para selects de filtro
        all_broadcasters = [r[0] for r in conn.execute("SELECT DISTINCT broadcaster FROM events ORDER BY broadcaster ASC").fetchall()]
        all_prefixes = [r[0] for r in conn.execute("SELECT DISTINCT prefix_code FROM events ORDER BY prefix_code ASC").fetchall()]

    # Agregações analíticas do período
    by_broadcaster: Dict[str, int] = {}
    by_prefix: Dict[str, int] = {}
    by_hour: Dict[str, int] = {f"{h:02d}h": 0 for h in range(24)}

    for ev in events:
        bc = ev["broadcaster"] or "A Definir"
        by_broadcaster[bc] = by_broadcaster.get(bc, 0) + 1
        pr = ev["prefix_code"] or "FUT"
        by_prefix[pr] = by_prefix.get(pr, 0) + 1
        hr = (ev["event_time"] or "00:00")[:2]
        hk = f"{hr}h"
        if hk in by_hour:
            by_hour[hk] += 1

    top_broadcasters = sorted(by_broadcaster.items(), key=lambda x: x[1], reverse=True)[:10]
    modality_dist = [
        {
            "code": code,
            "modality": pref_meta.get(code, {}).get("modality", code),
            "color": pref_meta.get(code, {}).get("color", "#3b82f6"),
            "count": cnt,
        }
        for code, cnt in sorted(by_prefix.items(), key=lambda x: x[1], reverse=True)
    ]

    settings = get_all_settings()
    return {
        "success": True,
        "period": {"date_from": df, "date_to": dt, "default_d1": d_default},
        "kpis": {
            "period_events": len(events),
            "total_db_events": total_db,
            "active_broadcasters": len(by_broadcaster),
            "active_modalities": len(by_prefix),
            "sources_active": len(active_sources),
            "sources_healthy": len(ok_sources),
            "sources_relearn": sum(1 for s in active_sources if s.get("needs_relearn")),
            "duplicates_blocked": int(dup_sum or 0),
            "reviewed_count": sum(1 for e in events if e.get("is_reviewed")),
            "pending_count": sum(1 for e in events if not e.get("is_reviewed")),
            "cross_confirmed_count": sum(1 for e in events if int(e.get("confirmed_count") or 1) >= 2),
        },
        "charts": {
            "top_broadcasters": [{"label": k, "count": v} for k, v in top_broadcasters],
            "modalities": modality_dist,
            "hourly_peaks": [{"hour": k, "count": v} for k, v in by_hour.items()],
            "daily_trend": [{"date_iso": r["event_date_iso"], "date": r["event_date"], "count": r["cnt"]} for r in daily_rows],
        },
        "filters": {
            "broadcasters": all_broadcasters,
            "prefixes": all_prefixes,
        },
        "scheduler": get_scheduler_status(),
        "headless_mode": bool(settings.get("headless_mode", True)),
        "last_job": dict(last_job_row) if last_job_row else None,
    }


# --- CRUD Eventos Canônicos ---

@app.get("/api/events")
def api_list_events(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    broadcaster: Optional[str] = None,
    prefix: Optional[str] = None,
    championship: Optional[str] = None,
    source: Optional[str] = None,
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: Optional[str] = None,
    col_date: Optional[str] = None,
    col_broadcaster: Optional[str] = None,
    col_time: Optional[str] = None,
    col_home: Optional[str] = None,
    col_away: Optional[str] = None,
    col_championship: Optional[str] = None,
    col_source: Optional[str] = None,
    only_pending: bool = False,
    limit: int = Query(default=500, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
    user: Dict[str, Any] = Depends(get_current_user),
):
    data = _query_events(
        date_from, date_to, broadcaster, prefix, championship, source, search, limit, offset,
        sort_by=sort_by, sort_dir=sort_dir,
        col_date=col_date, col_broadcaster=col_broadcaster, col_time=col_time,
        col_home=col_home, col_away=col_away, col_championship=col_championship, col_source=col_source,
        only_pending=only_pending,
    )
    return {"success": True, **data}


@app.post("/api/events")
def api_create_event(payload: EventPayload, user: Dict[str, Any] = Depends(require_operator)):
    norm = normalize_event_record(
        {
            "DATA": payload.event_date,
            "EMISSORA": payload.broadcaster,
            "HORA": payload.event_time,
            "TIME CASA": payload.home_team,
            "TIME VISITANTE": payload.away_team,
            "CAMPEONATO": payload.championship,
            "source_url": payload.source_url,
        },
        source_slug="manual",
        source_name=payload.source_name or "Cadastro Manual",
    )
    if not norm:
        raise HTTPException(status_code=400, detail="Dados do evento insuficientes (TIME CASA obrigatório).")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        exists = conn.execute("SELECT id FROM events WHERE dedup_key = ?", (norm["dedup_key"],)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="Evento duplicado já existe na base para a mesma DATA, HORA, TIME CASA e EMISSORA.")
        cur = conn.execute(
            """INSERT INTO events
               (event_date, event_date_iso, broadcaster, event_time, home_team, away_team,
                championship, prefix_code, source_slug, source_name, source_url, raw_title,
                dedup_key, is_reviewed, is_manual, created_at, updated_at, updated_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
            (
                norm["event_date"], norm["event_date_iso"], norm["broadcaster"], norm["event_time"],
                norm["home_team"], norm["away_team"], norm["championship"], norm["prefix_code"],
                payload.source_name or "Cadastro Manual", norm["source_url"], norm["raw_title"],
                norm["dedup_key"], 1 if payload.is_reviewed else 0, now, now, user["username"],
            ),
        )
        created = conn.execute("SELECT * FROM events WHERE id = ?", (cur.lastrowid,)).fetchone()
        record_event_audit(
            conn, cur.lastrowid, "create", user["username"],
            f"Evento manual criado: {norm['home_team']} x {norm['away_team']} ({norm['broadcaster']})",
            {}, dict(created),
        )
    logger.info(f"Evento manual #{cur.lastrowid} criado por {user['username']}: {norm['home_team']} x {norm['away_team']} ({norm['broadcaster']}).")
    return {"success": True, "event": dict(created)}


@app.put("/api/events/{event_id}")
def api_update_event(event_id: int, payload: EventPayload, user: Dict[str, Any] = Depends(require_operator)):
    norm = normalize_event_record(
        {
            "DATA": payload.event_date,
            "EMISSORA": payload.broadcaster,
            "HORA": payload.event_time,
            "TIME CASA": payload.home_team,
            "TIME VISITANTE": payload.away_team,
            "CAMPEONATO": payload.championship,
            "source_url": payload.source_url,
        }
    )
    if not norm:
        raise HTTPException(status_code=400, detail="TIME CASA é obrigatório.")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Evento não encontrado.")
        conflict = conn.execute("SELECT id FROM events WHERE dedup_key = ? AND id != ?", (norm["dedup_key"], event_id)).fetchone()
        if conflict:
            raise HTTPException(status_code=409, detail="Já existe outro registro com a mesma chave (DATA, HORA, TIME CASA, EMISSORA).")

        conn.execute(
            """UPDATE events
               SET event_date = ?, event_date_iso = ?, broadcaster = ?, event_time = ?,
                   home_team = ?, away_team = ?, championship = ?, prefix_code = ?,
                   source_url = ?, dedup_key = ?, is_reviewed = ?, updated_at = ?, updated_by = ?
               WHERE id = ?""",
            (
                norm["event_date"], norm["event_date_iso"], norm["broadcaster"], norm["event_time"],
                norm["home_team"], norm["away_team"], norm["championship"], norm["prefix_code"],
                payload.source_url or existing["source_url"], norm["dedup_key"],
                1 if payload.is_reviewed else 0, now, user["username"], event_id,
            ),
        )
        updated = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        record_event_audit(
            conn, event_id, "update", user["username"],
            f"Evento #{event_id} editado: {norm['home_team']} ({norm['broadcaster']} {norm['event_time']})",
            dict(existing), dict(updated),
        )
    logger.info(f"Evento #{event_id} atualizado por {user['username']}.")
    return {"success": True, "event": dict(updated)}


@app.patch("/api/events/{event_id}/inline")
def api_inline_patch_event(event_id: int, req: InlineEventPatchRequest, user: Dict[str, Any] = Depends(require_operator)):
    allowed = {"event_time", "broadcaster", "home_team", "away_team", "championship", "is_reviewed", "event_date"}
    if req.field not in allowed:
        raise HTTPException(status_code=400, detail=f"Campo '{req.field}' não suportado para edição inline.")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Evento não encontrado.")
        ex_d = dict(existing)

        if req.field == "is_reviewed":
            val_int = 1 if bool(req.value) else 0
            conn.execute(
                "UPDATE events SET is_reviewed = ?, updated_at = ?, updated_by = ? WHERE id = ?",
                (val_int, now, user["username"], event_id),
            )
            updated = dict(conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone())
            record_event_audit(
                conn, event_id, "review_toggle", user["username"],
                f"Evento #{event_id} marcado como {'Conferido' if val_int else 'Pendente'}",
                {"is_reviewed": ex_d["is_reviewed"]}, {"is_reviewed": val_int},
            )
            return {"success": True, "event": updated}

        merged = {
            "DATA": req.value if req.field == "event_date" else ex_d["event_date"],
            "HORA": req.value if req.field == "event_time" else ex_d["event_time"],
            "EMISSORA": req.value if req.field == "broadcaster" else ex_d["broadcaster"],
            "TIME CASA": req.value if req.field == "home_team" else ex_d["home_team"],
            "TIME VISITANTE": req.value if req.field == "away_team" else ex_d["away_team"],
            "CAMPEONATO": req.value if req.field == "championship" else ex_d["championship"],
        }
        norm = normalize_event_record(merged)
        if not norm:
            raise HTTPException(status_code=400, detail="Valor inválido para o campo.")

        conflict = conn.execute("SELECT id FROM events WHERE dedup_key = ? AND id != ?", (norm["dedup_key"], event_id)).fetchone()
        if conflict:
            raise HTTPException(status_code=409, detail="Alteração gera duplicata com outro evento já existente.")

        conn.execute(
            """UPDATE events
               SET event_date = ?, event_date_iso = ?, broadcaster = ?, event_time = ?,
                   home_team = ?, away_team = ?, championship = ?, prefix_code = ?,
                   dedup_key = ?, is_reviewed = 1, updated_at = ?, updated_by = ?
               WHERE id = ?""",
            (
                norm["event_date"], norm["event_date_iso"], norm["broadcaster"], norm["event_time"],
                norm["home_team"], norm["away_team"], norm["championship"], norm["prefix_code"],
                norm["dedup_key"], now, user["username"], event_id,
            ),
        )
        updated = dict(conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone())
        record_event_audit(
            conn, event_id, "inline_edit", user["username"],
            f"Edição inline em #{event_id} ({req.field}): '{ex_d.get(req.field)}' -> '{updated.get(req.field)}'",
            {req.field: ex_d.get(req.field)}, {req.field: updated.get(req.field)},
        )
    return {"success": True, "event": updated}


@app.post("/api/events/bulk")
def api_bulk_events(req: BulkEventsRequest, user: Dict[str, Any] = Depends(require_operator)):
    if not req.ids:
        raise HTTPException(status_code=400, detail="Selecione ao menos um evento.")
    ids = [int(i) for i in req.ids]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    affected = 0

    with get_conn() as conn:
        if req.action in ("mark_reviewed", "mark_pending"):
            val = 1 if req.action == "mark_reviewed" else 0
            ph = ",".join("?" for _ in ids)
            cur = conn.execute(
                f"UPDATE events SET is_reviewed = ?, updated_at = ?, updated_by = ? WHERE id IN ({ph})",
                [val, now, user["username"]] + ids,
            )
            affected = cur.rowcount
            record_event_audit(
                conn, None, req.action, user["username"],
                f"Ação em lote ({'Conferido' if val else 'Pendente'}) aplicada a {affected} evento(s).",
                {"ids": ids}, {"is_reviewed": val},
            )
        elif req.action == "delete":
            ph = ",".join("?" for _ in ids)
            cur = conn.execute(f"DELETE FROM events WHERE id IN ({ph})", ids)
            affected = cur.rowcount
            record_event_audit(
                conn, None, "bulk_delete", user["username"],
                f"Exclusão em lote de {affected} evento(s).",
                {"ids": ids}, {},
            )
        elif req.action == "update_fields":
            for eid in ids:
                row = conn.execute("SELECT * FROM events WHERE id = ?", (eid,)).fetchone()
                if not row:
                    continue
                d = dict(row)
                new_bc = req.broadcaster.strip() if req.broadcaster and req.broadcaster.strip() else d["broadcaster"]
                new_comp = req.championship.strip() if req.championship and req.championship.strip() else d["championship"]
                if req.prefix_code and req.prefix_code.strip():
                    pcode = req.prefix_code.strip().upper()
                    body = new_comp.split(" ", 1)[1] if " " in new_comp else new_comp
                    new_comp = f"{pcode} {body}"
                norm = normalize_event_record({
                    "DATA": d["event_date"], "HORA": d["event_time"], "EMISSORA": new_bc,
                    "TIME CASA": d["home_team"], "TIME VISITANTE": d["away_team"], "CAMPEONATO": new_comp,
                })
                if not norm:
                    continue
                conflict = conn.execute("SELECT id FROM events WHERE dedup_key = ? AND id != ?", (norm["dedup_key"], eid)).fetchone()
                if conflict:
                    continue
                conn.execute(
                    """UPDATE events
                       SET broadcaster = ?, championship = ?, prefix_code = ?, dedup_key = ?,
                           updated_at = ?, updated_by = ?
                       WHERE id = ?""",
                    (norm["broadcaster"], norm["championship"], norm["prefix_code"], norm["dedup_key"], now, user["username"], eid),
                )
                affected += 1
            record_event_audit(
                conn, None, "bulk_update", user["username"],
                f"Atualização em lote aplicada a {affected} evento(s).",
                {"ids": ids}, {"broadcaster": req.broadcaster, "prefix_code": req.prefix_code, "championship": req.championship},
            )
        else:
            raise HTTPException(status_code=400, detail="Ação em lote inválida.")

    logger.info(f"Ação em lote '{req.action}' por {user['username']}: {affected} evento(s) afetados.")
    return {"success": True, "affected": affected}


@app.post("/api/events/cleanup-normalize")
def api_cleanup_normalize_events(user: Dict[str, Any] = Depends(require_operator)):
    """
    Higieniza e re-normaliza os eventos já salvos no banco:
      1. Remove programas/debates editoriais (sem confronto em modalidade coletiva)
      2. Remove emissoras regionais estrangeiras (EUA RSNs) vazadas de feeds globais
      3. Re-aplica normalização canônica de emissora (ex: sportv -> SporTV), prefixo
         (ex: Basquete -> BAS) e campeonato limpo, deduplicando colisões.
    """
    removed_editorial = 0
    removed_foreign = 0
    removed_dups = 0
    updated_count = 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM events ORDER BY id ASC").fetchall()
        for r in rows:
            d = dict(r)
            eid = d["id"]
            if d.get("is_manual"):
                continue

            # 1. Remove debates/programas editoriais do YouTube sem confronto em modalidade coletiva
            allow_indiv = d.get("prefix_code", "") in ("AUT", "MTC", "SRF", "SKT")
            if not (d.get("away_team") or "").strip():
                check_title = d.get("raw_title") or d.get("home_team") or ""
                if is_editorial_or_non_match_title(check_title, allow_individual=allow_indiv):
                    conn.execute("DELETE FROM events WHERE id = ?", (eid,))
                    removed_editorial += 1
                    continue

            # 2. Remove emissoras regionais dos EUA vindas da ESPN NBA
            if d.get("source_slug") == "espn_epg" and not is_valid_brazil_broadcaster(d.get("broadcaster", "")):
                conn.execute("DELETE FROM events WHERE id = ?", (eid,))
                removed_foreign += 1
                continue

            # 3. Re-normaliza times, emissora, prefixo (removendo prefixo antigo para reclassificar) e campeonato
            raw_comp_no_pref = re.sub(r"^[A-Z]{3}\s+", "", str(d.get("championship") or "")).strip()
            raw_title = str(d.get("raw_title") or "").strip()
            reparse_from_title = (
                d.get("source_slug") == "youtube_official"
                and bool(raw_title)
            )
            norm = normalize_event_record(
                {
                    "DATA": d["event_date"],
                    "HORA": d["event_time"],
                    "EMISSORA": d["broadcaster"],
                    "TIME CASA": "" if reparse_from_title else d["home_team"],
                    "TIME VISITANTE": "" if reparse_from_title else d["away_team"],
                    "CAMPEONATO": raw_comp_no_pref,
                    "raw_title": raw_title,
                },
                source_slug=d.get("source_slug") or "",
                source_name=d.get("source_name") or "",
            )
            if not norm:
                conn.execute("DELETE FROM events WHERE id = ?", (eid,))
                removed_editorial += 1
                continue

            changed = (
                norm["home_team"] != d["home_team"]
                or norm["away_team"] != d["away_team"]
                or norm["broadcaster"] != d["broadcaster"]
                or norm["championship"] != d["championship"]
                or norm["prefix_code"] != d["prefix_code"]
                or norm["dedup_key"] != d["dedup_key"]
            )
            if changed:
                conflict = conn.execute("SELECT id FROM events WHERE dedup_key = ? AND id != ?", (norm["dedup_key"], eid)).fetchone()
                if conflict:
                    conn.execute("DELETE FROM events WHERE id = ?", (eid,))
                    removed_dups += 1
                else:
                    conn.execute(
                        """UPDATE events
                           SET home_team = ?, away_team = ?, broadcaster = ?, championship = ?,
                               prefix_code = ?, dedup_key = ?, updated_at = ?, updated_by = ?
                           WHERE id = ?""",
                        (
                            norm["home_team"], norm["away_team"], norm["broadcaster"],
                            norm["championship"], norm["prefix_code"], norm["dedup_key"],
                            now, user["username"], eid,
                        ),
                    )
                    updated_count += 1

        record_event_audit(
            conn, None, "cleanup_normalize", user["username"],
            f"Higienização da base: {updated_count} re-normalizados, {removed_editorial} debates removidos, {removed_foreign} emissoras EUA removidas, {removed_dups} duplicatas fundidas.",
            {}, {"updated": updated_count, "removed_editorial": removed_editorial, "removed_foreign": removed_foreign, "removed_dups": removed_dups},
        )

    logger.info(
        f"Higienização concluída por {user['username']}: updated={updated_count}, editorial={removed_editorial}, foreign={removed_foreign}, dups={removed_dups}"
    )
    return {
        "success": True,
        "updated": updated_count,
        "removed_editorial": removed_editorial,
        "removed_foreign": removed_foreign,
        "removed_dups": removed_dups,
    }


@app.get("/api/audit/events")
def api_event_audit_history(limit: int = Query(default=60, ge=1, le=300), user: Dict[str, Any] = Depends(get_current_user)):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM event_audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["before"] = json.loads(d.get("before_json") or "{}")
            d["after"] = json.loads(d.get("after_json") or "{}")
        except Exception:
            d["before"], d["after"] = {}, {}
        out.append(d)
    return {"success": True, "audits": out}


@app.delete("/api/events/{event_id}")
def api_delete_event(event_id: int, user: Dict[str, Any] = Depends(require_operator)):
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Evento não encontrado.")
        conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
        record_event_audit(
            conn, event_id, "delete", user["username"],
            f"Evento #{event_id} excluído: {existing['home_team']} ({existing['broadcaster']} {existing['event_date']})",
            dict(existing), {},
        )
    logger.info(f"Evento #{event_id} excluído por {user['username']}.")
    return {"success": True}


# --- Coleta Manual / Status / Histórico ---

@app.post("/api/collect/run")
def api_run_collection(req: CollectRunRequest, user: Dict[str, Any] = Depends(require_operator)):
    target_date = req.target_date or default_target_date_iso()
    target_date_end = req.target_date_end or target_date
    if req.sync:
        res = run_collection_sync(
            target_date_iso=target_date,
            target_date_end_iso=target_date_end,
            source_slugs=req.source_slugs,
            trigger_type="manual",
            triggered_by=user["username"],
        )
        return {"success": True, "job_id": res.get("id"), "job": res}
    job_id = start_collection_async(
        target_date_iso=target_date,
        target_date_end_iso=target_date_end,
        source_slugs=req.source_slugs,
        trigger_type="manual",
        triggered_by=user["username"],
    )
    return {"success": True, "job_id": job_id, "target_date": target_date, "target_date_end": target_date_end}


@app.get("/api/browser/live-frame")
def api_browser_live_frame(user: Dict[str, Any] = Depends(get_current_user)):
    return {"success": True, **get_live_browser_frame()}


@app.get("/api/collect/status/{job_id}")
def api_collect_status(job_id: int, user: Dict[str, Any] = Depends(get_current_user)):
    job = get_live_job_status(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job de coleta não encontrado.")
    return {"success": True, "job": job}


@app.get("/api/collect/jobs")
def api_collect_jobs(limit: int = Query(default=30, ge=1, le=200), user: Dict[str, Any] = Depends(get_current_user)):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM collection_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    jobs = []
    for r in rows:
        d = dict(r)
        try:
            d["summary"] = json.loads(d.get("summary_json") or "{}")
        except Exception:
            d["summary"] = {}
        jobs.append(d)
    return {"success": True, "jobs": jobs}


# --- Exportação Excel Canônica ---

@app.get("/api/export/excel")
def api_export_excel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    broadcaster: Optional[str] = None,
    prefix: Optional[str] = None,
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: Optional[str] = None,
    col_date: Optional[str] = None,
    col_broadcaster: Optional[str] = None,
    col_time: Optional[str] = None,
    col_home: Optional[str] = None,
    col_away: Optional[str] = None,
    col_championship: Optional[str] = None,
    col_source: Optional[str] = None,
    user: Dict[str, Any] = Depends(get_current_user),
):
    data = _query_events(
        date_from, date_to, broadcaster, prefix, None, None, search, limit=50000, offset=0,
        sort_by=sort_by, sort_dir=sort_dir,
        col_date=col_date, col_broadcaster=col_broadcaster, col_time=col_time,
        col_home=col_home, col_away=col_away, col_championship=col_championship, col_source=col_source,
    )
    xlsx_bytes = build_canonical_workbook_bytes(data["events"])
    label = date_from or datetime.now(BRT).strftime("%Y-%m-%d")
    if date_to and date_to != date_from:
        label = f"{label}_a_{date_to}"
    filename = f"Grade_Esportiva_{label}.xlsx"
    logger.info(f"Exportação Excel ({len(data['events'])} registros) gerada por {user['username']}: {filename}")
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/export/append-master")
def api_export_append_master(
    body: Dict[str, Any],
    user: Dict[str, Any] = Depends(require_operator),
):
    settings = get_all_settings()
    file_path = (body.get("file_path") or settings.get("excel_master_path") or "").strip()
    if not file_path:
        raise HTTPException(status_code=400, detail="Configure o caminho da planilha mestre (Pasta1.xlsx) em Configurações ou informe no modal.")

    data = _query_events(
        date_from=body.get("date_from"),
        date_to=body.get("date_to"),
        broadcaster=body.get("broadcaster"),
        prefix=body.get("prefix"),
        search=body.get("search"),
        sort_by=body.get("sort_by"),
        sort_dir=body.get("sort_dir"),
        col_date=body.get("col_date"),
        col_broadcaster=body.get("col_broadcaster"),
        col_time=body.get("col_time"),
        col_home=body.get("col_home"),
        col_away=body.get("col_away"),
        col_championship=body.get("col_championship"),
        col_source=body.get("col_source"),
        limit=50000,
    )
    stats = append_events_to_file(
        file_path,
        data["events"],
        create_backup=bool(settings.get("excel_auto_backup", True)),
    )
    return {"success": True, **stats}


@app.post("/api/export/append-upload")
async def api_export_append_upload(
    file: UploadFile = File(...),
    date_from: Optional[str] = Form(default=None),
    date_to: Optional[str] = Form(default=None),
    broadcaster: Optional[str] = Form(default=None),
    prefix: Optional[str] = Form(default=None),
    search: Optional[str] = Form(default=None),
    sort_by: Optional[str] = Form(default=None),
    sort_dir: Optional[str] = Form(default=None),
    col_date: Optional[str] = Form(default=None),
    col_broadcaster: Optional[str] = Form(default=None),
    col_time: Optional[str] = Form(default=None),
    col_home: Optional[str] = Form(default=None),
    col_away: Optional[str] = Form(default=None),
    col_championship: Optional[str] = Form(default=None),
    col_source: Optional[str] = Form(default=None),
    user: Dict[str, Any] = Depends(get_current_user),
):
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Envie um arquivo Excel válido (.xlsx).")
    raw_bytes = await file.read()
    data = _query_events(
        date_from, date_to, broadcaster, prefix, None, None, search, limit=50000,
        sort_by=sort_by, sort_dir=sort_dir,
        col_date=col_date, col_broadcaster=col_broadcaster, col_time=col_time,
        col_home=col_home, col_away=col_away, col_championship=col_championship, col_source=col_source,
    )
    try:
        out_bytes, stats = append_events_to_bytes(raw_bytes, data["events"])
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Erro ao processar planilha enviada: {exc}")

    out_name = Path(file.filename).stem + "_atualizada.xlsx"
    logger.info(f"Append via upload por {user['username']}: +{stats['appended']} novos, {stats['duplicates_skipped']} duplicatas.")
    return Response(
        content=out_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{out_name}"',
            "X-Grade-Appended": str(stats["appended"]),
            "X-Grade-Duplicates": str(stats["duplicates_skipped"]),
        },
    )


@app.post("/api/export/validate-path")
def api_validate_excel_path(body: Dict[str, Any], user: Dict[str, Any] = Depends(require_operator)):
    return validate_master_excel_path(body.get("file_path", ""))


@app.post("/api/export/excel-selected")
def api_export_excel_selected(body: Dict[str, Any], user: Dict[str, Any] = Depends(get_current_user)):
    ids = [int(i) for i in (body.get("ids") or [])]
    if not ids:
        raise HTTPException(status_code=400, detail="Nenhum evento selecionado para exportar.")
    ph = ",".join("?" for _ in ids)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM events WHERE id IN ({ph}) ORDER BY event_date_iso DESC, event_time ASC",
            ids,
        ).fetchall()
    xlsx_bytes = build_canonical_workbook_bytes([dict(r) for r in rows])
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="Grade_Esportiva_Selecionados.xlsx"'},
    )


@app.post("/api/import/excel")
async def api_import_excel(
    file: UploadFile = File(...),
    user: Dict[str, Any] = Depends(require_operator),
):
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Envie uma planilha Excel válida (.xlsx).")
    raw = await file.read()
    try:
        stats = import_events_from_excel_bytes(raw, actor=user["username"])
        return {"success": True, **stats}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Falha ao importar planilha Excel: {exc}")


# --- Fontes Oficiais & Site Learner Studio ---

@app.get("/api/sources")
def api_list_sources(user: Dict[str, Any] = Depends(get_current_user)):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM sources ORDER BY is_builtin DESC, id ASC").fetchall()
    result = []
    for r in rows:
        d = dict(r)
        try:
            d["recipe"] = json.loads(d.get("recipe_json") or "{}")
        except Exception:
            d["recipe"] = {}
        result.append(d)
    return {"success": True, "sources": result}


@app.put("/api/sources/{source_id}")
def api_update_source(source_id: int, req: SourceUpdateRequest, user: Dict[str, Any] = Depends(require_operator)):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        src = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        if not src:
            raise HTTPException(status_code=404, detail="Fonte não encontrada.")
        conn.execute(
            """UPDATE sources
               SET name = ?, url = ?, is_active = ?, default_broadcaster = ?,
                   default_prefix = ?, description = ?, recipe_json = ?,
                   needs_relearn = 0, updated_at = ?
               WHERE id = ?""",
            (
                req.name if req.name is not None else src["name"],
                req.url if req.url is not None else src["url"],
                (1 if req.is_active else 0) if req.is_active is not None else src["is_active"],
                req.default_broadcaster if req.default_broadcaster is not None else src["default_broadcaster"],
                req.default_prefix if req.default_prefix is not None else src["default_prefix"],
                req.description if req.description is not None else src["description"],
                json.dumps(req.recipe, ensure_ascii=False) if req.recipe is not None else src["recipe_json"],
                now, source_id,
            ),
        )
        updated = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
    return {"success": True, "source": dict(updated)}


@app.delete("/api/sources/{source_id}")
def api_delete_source(source_id: int, user: Dict[str, Any] = Depends(require_operator)):
    with get_conn() as conn:
        src = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        if not src:
            raise HTTPException(status_code=404, detail="Fonte não encontrada.")
        if src["is_builtin"]:
            raise HTTPException(status_code=400, detail="Conectores oficiais nativos não podem ser excluídos; você pode apenas pausá-los.")
        conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
    logger.info(f"Fonte aprendida '{src['name']}' removida por {user['username']}.")
    return {"success": True}


@app.post("/api/sources/{source_id}/test")
def api_test_source(source_id: int, body: Dict[str, Any] = {}, user: Dict[str, Any] = Depends(require_operator)):
    with get_conn() as conn:
        src = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        if not src:
            raise HTTPException(status_code=404, detail="Fonte não encontrada.")
    target_date = body.get("target_date") or default_target_date_iso()
    job = run_collection_sync(
        target_date_iso=target_date,
        source_slugs=[src["slug"]],
        trigger_type="test_source",
        triggered_by=user["username"],
    )
    return {"success": True, "job": job}


@app.get("/api/site-learner/templates")
def api_site_learner_templates(user: Dict[str, Any] = Depends(get_current_user)):
    return {"success": True, "templates": OFFICIAL_SITE_TEMPLATES}


# --- Radar de Descoberta Automática de Novas Fontes (Diário 10:00 BRT) ---

@app.get("/api/discovery/sources")
def api_discovery_list(
    status: str = Query(default="pending"),
    user: Dict[str, Any] = Depends(get_current_user),
):
    data = list_discovered_sources(status_filter=status)
    return {"success": True, **data, "radar": get_discovery_status(), "scheduler": get_scheduler_status()}


@app.get("/api/discovery/status")
def api_discovery_status(user: Dict[str, Any] = Depends(get_current_user)):
    return {"success": True, **get_discovery_status()}


@app.post("/api/discovery/run")
def api_discovery_run(body: Dict[str, Any] = {}, user: Dict[str, Any] = Depends(require_operator)):
    focus_q = str(body.get("focus_query") or "").strip()
    if body.get("sync"):
        st = run_source_discovery_sync(triggered_by=user["username"], focus_query=focus_q)
        return {"success": True, **st}
    st = start_source_discovery_async(triggered_by=user["username"], focus_query=focus_q)
    return {"success": True, **st}


@app.post("/api/discovery/{disc_id}/approve")
def api_discovery_approve(disc_id: int, body: Dict[str, Any] = {}, user: Dict[str, Any] = Depends(require_operator)):
    as_official = bool(body.get("as_official", False))
    try:
        return approve_discovered_source(disc_id, as_official=as_official, actor=user["username"])
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/discovery/{disc_id}/reject")
def api_discovery_reject(disc_id: int, user: Dict[str, Any] = Depends(require_operator)):
    ok = reject_discovered_source(disc_id, actor=user["username"])
    if not ok:
        raise HTTPException(status_code=404, detail="Sugestão não encontrada.")
    return {"success": True}


@app.post("/api/sources/{source_id}/approve-draft")
def api_approve_draft_recipe(source_id: int, user: Dict[str, Any] = Depends(require_operator)):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        src = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        if not src:
            raise HTTPException(status_code=404, detail="Fonte não encontrada.")
        draft = (src["draft_recipe_json"] or "").strip()
        if not draft:
            raise HTTPException(status_code=400, detail="Esta fonte não possui receita auto-curada pendente.")
        conn.execute(
            """UPDATE sources
               SET recipe_json = ?, draft_recipe_json = '', draft_preview_count = 0,
                   draft_created_at = '', needs_relearn = 0, consecutive_failures = 0,
                   last_status = 'ok', last_error = '', updated_at = ?
               WHERE id = ?""",
            (draft, now, source_id),
        )
    logger.info(f"Receita auto-curada aprovada por {user['username']} para fonte '{src['name']}'.")
    return {"success": True, "message": f"Receita auto-curada aplicada à fonte '{src['name']}'!"}


@app.post("/api/site-learner/analyze")
def api_site_learner_analyze(req: SiteLearnRequest, user: Dict[str, Any] = Depends(require_operator)):
    result = learn_site(
        url=req.url,
        user_instruction=req.user_instruction,
        default_broadcaster=req.default_broadcaster,
        default_prefix=req.default_prefix,
        force_visible=req.force_visible,
        feedback=req.feedback,
        previous_recipe=req.previous_recipe,
        operator=user["username"],
    )
    return result


@app.post("/api/site-learner/save")
def api_site_learner_save(req: SiteSaveRequest, user: Dict[str, Any] = Depends(require_operator)):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    clean_name = req.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Informe um nome para a nova fonte oficial.")

    recipe_str = json.dumps(req.recipe, ensure_ascii=False)
    slug_base = re.sub(r"[^a-z0-9]+", "_", clean_name.lower()).strip("_") or "site_oficial"

    with get_conn() as conn:
        if req.source_id:
            existing = conn.execute("SELECT * FROM sources WHERE id = ?", (req.source_id,)).fetchone()
            if not existing:
                raise HTTPException(status_code=404, detail="Fonte para atualização não encontrada.")
            conn.execute(
                """UPDATE sources
                   SET name = ?, url = ?, default_broadcaster = ?, default_prefix = ?,
                       description = ?, user_instruction = ?, recipe_json = ?,
                       is_active = 1, needs_relearn = 0, updated_at = ?
                   WHERE id = ?""",
                (
                    clean_name, req.url.strip(), req.default_broadcaster.strip(),
                    req.default_prefix.strip().upper(), req.description.strip(),
                    req.user_instruction.strip(), recipe_str, now, req.source_id,
                ),
            )
            src_row = conn.execute("SELECT * FROM sources WHERE id = ?", (req.source_id,)).fetchone()
            slug = src_row["slug"]
        else:
            slug = f"custom_{slug_base}"
            suffix = 1
            while conn.execute("SELECT id FROM sources WHERE slug = ?", (slug,)).fetchone():
                suffix += 1
                slug = f"custom_{slug_base}_{suffix}"
            cur = conn.execute(
                """INSERT INTO sources
                   (slug, name, source_type, url, default_broadcaster, default_prefix,
                    description, user_instruction, recipe_json, is_official, is_builtin,
                    is_active, last_status, created_at, updated_at)
                   VALUES (?, ?, 'learned_recipe', ?, ?, ?, ?, ?, ?, 1, 0, 1, 'ok', ?, ?)""",
                (
                    slug, clean_name, req.url.strip(), req.default_broadcaster.strip(),
                    req.default_prefix.strip().upper(),
                    req.description.strip() or f"Fonte oficial aprendida via Site Learner ({req.recipe.get('strategy', 'recipe')}).",
                    req.user_instruction.strip(), recipe_str, now, now,
                ),
            )
            src_row = conn.execute("SELECT * FROM sources WHERE id = ?", (cur.lastrowid,)).fetchone()

    imported_count = 0
    if req.import_preview_events:
        from app.collectors.orchestrator import _insert_normalized_events
        to_insert = []
        for ev in req.import_preview_events:
            norm = normalize_event_record(
                ev,
                default_broadcaster=req.default_broadcaster,
                default_prefix=req.default_prefix,
                source_slug=slug,
                source_name=clean_name,
            )
            if norm:
                to_insert.append(norm)
        stats = _insert_normalized_events(to_insert, actor=user["username"])
        imported_count = stats["inserted"]

    logger.info(f"Nova fonte oficial '{clean_name}' salva por {user['username']} (importados agora: {imported_count}).")
    return {"success": True, "source": dict(src_row), "imported_now": imported_count}


# --- Canais Oficiais YouTube ---

@app.get("/api/youtube/channels")
def api_list_yt_channels(user: Dict[str, Any] = Depends(get_current_user)):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM youtube_channels ORDER BY id ASC").fetchall()
    return {"success": True, "channels": [dict(r) for r in rows]}


@app.post("/api/youtube/channels")
def api_add_yt_channel(req: YouTubeChannelRequest, user: Dict[str, Any] = Depends(require_operator)):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        try:
            cur = conn.execute(
                """INSERT INTO youtube_channels (channel_id, name, broadcaster, default_prefix, is_active, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (req.channel_id.strip(), req.name.strip(), req.broadcaster.strip(), req.default_prefix.strip().upper(), 1 if req.is_active else 0, now),
            )
            row = conn.execute("SELECT * FROM youtube_channels WHERE id = ?", (cur.lastrowid,)).fetchone()
        except Exception:
            raise HTTPException(status_code=409, detail="Este Channel ID do YouTube já está cadastrado.")
    logger.info(f"Canal YouTube oficial adicionado por {user['username']}: {req.name} ({req.channel_id}).")
    return {"success": True, "channel": dict(row)}


@app.delete("/api/youtube/channels/{ch_id}")
def api_delete_yt_channel(ch_id: int, user: Dict[str, Any] = Depends(require_operator)):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM youtube_channels WHERE id = ?", (ch_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Canal YouTube não encontrado.")
    return {"success": True}


# --- Central de Logs ---

@app.get("/api/logs")
def api_get_logs(
    limit: int = Query(default=200, ge=10, le=1000),
    severity: Optional[str] = None,
    module: Optional[str] = None,
    search: Optional[str] = None,
    user: Dict[str, Any] = Depends(get_current_user),
):
    data = read_logs(limit=limit, severity=severity, module=module, search=search)
    return {"success": True, **data}


@app.get("/api/logs/download")
def api_download_logs(user: Dict[str, Any] = Depends(get_current_user)):
    if not LOG_FILE.exists():
        LOG_FILE.write_text("", encoding="utf-8")
    return FileResponse(str(LOG_FILE), media_type="text/plain", filename="grade_esportiva.log")


@app.post("/api/logs/clear")
def api_clear_logs(user: Dict[str, Any] = Depends(require_admin)):
    clear_logs()
    return {"success": True}


# --- Configurações, APIs, Prefixos e Aliases ---

@app.get("/api/settings")
def api_get_settings(user: Dict[str, Any] = Depends(get_current_user)):
    settings = get_all_settings()
    yt_key = get_youtube_api_key()
    return {
        "success": True,
        "settings": settings,
        "secrets": {
            "youtube_configured": bool(yt_key),
            "youtube_api_key_masked": mask_secret(yt_key),
            "github_configured": bool(get_github_token()),
            "github_token_masked": get_github_token_masked(),
            "gemini": get_ai_usage_summary(),
        },
        "scheduler": get_scheduler_status(),
    }


@app.put("/api/settings")
def api_update_settings(body: Dict[str, Any], user: Dict[str, Any] = Depends(require_admin)):
    if "youtube_api_key" in body:
        set_youtube_api_key(body.pop("youtube_api_key"))
    if "gemini_api_key" in body:
        set_gemini_key(body.pop("gemini_api_key"))
    if "github_token" in body:
        set_github_token(body.pop("github_token"))

    updated = update_settings(body)
    reconfigure_scheduler()
    logger.info(
        f"Configurações atualizadas por {user['username']} "
        f"(headless={updated.get('headless_mode')}, agendamento={updated.get('schedule_enabled')}@{updated.get('schedule_time')})."
    )
    return {
        "success": True,
        "settings": updated,
        "scheduler": get_scheduler_status(),
        "secrets": {
            "youtube_configured": bool(get_youtube_api_key()),
            "youtube_api_key_masked": mask_secret(get_youtube_api_key()),
            "github_configured": bool(get_github_token()),
            "github_token_masked": get_github_token_masked(),
            "gemini": get_ai_usage_summary(),
        },
    }


@app.post("/api/settings/test-youtube")
def api_test_youtube(body: Dict[str, Any] = {}, user: Dict[str, Any] = Depends(require_admin)):
    return test_youtube_api_key(body.get("api_key", ""))


@app.post("/api/settings/test-gemini")
def api_test_gemini(body: Dict[str, Any] = {}, user: Dict[str, Any] = Depends(require_admin)):
    return test_gemini_connection(body.get("api_key"), body.get("model"))


@app.get("/api/prefixes")
def api_list_prefixes(user: Dict[str, Any] = Depends(get_current_user)):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM prefix_dictionary ORDER BY code ASC").fetchall()
    return {"success": True, "prefixes": [dict(r) for r in rows]}


@app.post("/api/prefixes")
def api_upsert_prefix(req: PrefixRequest, user: Dict[str, Any] = Depends(require_admin)):
    code = req.code.strip().upper()[:8]
    if not code:
        raise HTTPException(status_code=400, detail="Código do prefixo inválido.")
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO prefix_dictionary (code, modality, color, is_individual, examples, keywords)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(code) DO UPDATE SET
                 modality=excluded.modality, color=excluded.color,
                 is_individual=excluded.is_individual, examples=excluded.examples, keywords=excluded.keywords""",
            (code, req.modality.strip(), req.color.strip(), 1 if req.is_individual else 0, req.examples.strip(), req.keywords.strip()),
        )
    logger.info(f"Prefixo canônico '{code}' salvo por {user['username']}.")
    return {"success": True}


@app.delete("/api/prefixes/{code}")
def api_delete_prefix(code: str, user: Dict[str, Any] = Depends(require_admin)):
    with get_conn() as conn:
        conn.execute("DELETE FROM prefix_dictionary WHERE UPPER(code) = UPPER(?)", (code,))
    return {"success": True}


@app.get("/api/aliases")
def api_list_aliases(user: Dict[str, Any] = Depends(get_current_user)):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM broadcaster_aliases ORDER BY canonical ASC, alias ASC").fetchall()
    return {"success": True, "aliases": [dict(r) for r in rows]}


@app.post("/api/aliases")
def api_upsert_alias(req: AliasRequest, user: Dict[str, Any] = Depends(require_admin)):
    al = req.alias.strip().lower()
    can = req.canonical.strip()
    if not al or not can:
        raise HTTPException(status_code=400, detail="Informe o alias e o nome canônico da emissora.")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO broadcaster_aliases (alias, canonical) VALUES (?, ?) ON CONFLICT(alias) DO UPDATE SET canonical=excluded.canonical",
            (al, can),
        )
    return {"success": True}


@app.delete("/api/aliases/{alias}")
def api_delete_alias(alias: str, user: Dict[str, Any] = Depends(require_admin)):
    with get_conn() as conn:
        conn.execute("DELETE FROM broadcaster_aliases WHERE LOWER(alias) = LOWER(?)", (alias,))
    return {"success": True}


# --- Active Directory (LDAP) & Usuários ---

@app.get("/api/ldap/config")
def api_get_ldap(user: Dict[str, Any] = Depends(get_current_user)):
    cfg = get_ldap_config(mask_password=True)
    is_admin = user.get("role") == "admin"
    if not is_admin:
        # Retorna visão segura somente-leitura sem credenciais de bind
        cfg = {
            "name": cfg.get("name", ""),
            "server": cfg.get("server", ""),
            "port": cfg.get("port", 389),
            "timeout_sec": cfg.get("timeout_sec", 5),
            "base_dn": cfg.get("base_dn", ""),
            "default_role": cfg.get("default_role", "operador"),
            "admin_users": cfg.get("admin_users", []),
            "is_active": cfg.get("is_active", True),
            "bind_user": "(restrito a admin)",
            "bind_password": "********",
        }
    return {"success": True, "config": cfg, "can_manage": is_admin}


@app.put("/api/ldap/config")
def api_save_ldap(body: Dict[str, Any], user: Dict[str, Any] = Depends(require_admin)):
    ok = save_ldap_config(body)
    promoted = sync_configured_ldap_admins()
    return {"success": ok, "promoted_admins": promoted, "config": get_ldap_config(mask_password=True)}


@app.post("/api/ldap/test")
def api_test_ldap(body: Dict[str, Any] = {}, user: Dict[str, Any] = Depends(require_admin)):
    return test_ldap_connection(body or None)


@app.get("/api/ldap/search")
def api_search_ldap(q: str = Query(default=""), user: Dict[str, Any] = Depends(require_admin)):
    return {"success": True, "results": search_ldap_directory(q)}


@app.get("/api/users")
def api_get_users(user: Dict[str, Any] = Depends(get_current_user)):
    is_admin = user.get("role") == "admin"
    users = list_users()
    if not is_admin:
        users = [
            {
                "id": u["id"],
                "username": u["username"],
                "full_name": u["full_name"],
                "role": u["role"],
                "auth_type": u["auth_type"],
                "is_active": u["is_active"],
                "last_login": u.get("last_login"),
            }
            for u in users
        ]
    return {"success": True, "users": users, "can_manage": is_admin}


@app.post("/api/users")
def api_create_user(req: UserCreateRequest, user: Dict[str, Any] = Depends(require_admin)):
    try:
        created = create_user(req.username, req.full_name, req.email, req.role, req.auth_type, req.password)
        return {"success": True, "user": created}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/users/{user_id}")
def api_update_user(user_id: int, req: UserUpdateRequest, user: Dict[str, Any] = Depends(require_admin)):
    ok = update_user(user_id, req.role, req.is_active, req.new_password)
    if not ok:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    return {"success": True}


@app.delete("/api/users/{user_id}")
def api_delete_user(user_id: int, user: Dict[str, Any] = Depends(require_admin)):
    ok, msg = delete_user(user_id, user["username"])
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"success": True, "message": msg}


# --- Arquivos Estáticos & SPA ---

STATIC_DIR = APP_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_spa():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return JSONResponse({"status": "GradeEsportiva API online", "docs": "/docs"})
    return FileResponse(str(index_file))

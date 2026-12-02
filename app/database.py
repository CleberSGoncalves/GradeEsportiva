# app/database.py
"""
Camada de persistência SQLite (WAL) da Central de Grade Esportiva.
Gerencia eventos canônicos, fontes oficiais, receitas aprendidas (Site Learner),
canais YouTube, dicionário de prefixos, aliases de emissoras, configurações,
histórico de execuções, auditoria de IA e controle de usuários/sessões.
"""
import json
import sqlite3
from datetime import datetime
from typing import Dict, Any, List, Optional
from contextlib import contextmanager

from app.config import DB_PATH, DATA_DIR, SECRETS_FILE

DEFAULT_SETTINGS: Dict[str, Any] = {
    "headless_mode": True,              # JÁ HABILITADO POR PADRÃO conforme solicitado
    "block_heavy_assets": True,         # Bloqueia imagens/fontes/mídia no Playwright
    "request_timeout_sec": 30,
    "max_retries": 2,
    "user_agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "schedule_enabled": True,
    "schedule_time": "09:00",           # Diariamente às 09:00 BRT
    "discovery_enabled": True,          # Radar diário de descoberta de novas fontes
    "discovery_time": "10:00",          # Diariamente às 10:00 BRT
    "default_window_days": 1,           # D-1
    "excel_master_path": "",            # Caminho opcional da Pasta1.xlsx
    "excel_auto_append": False,         # Auto-append após coleta agendada das 09:00
    "excel_auto_backup": True,          # Backup antes de alterar Pasta1.xlsx
    "gemini_enabled": True,
    "gemini_model": "gemini-2.5-flash",
    "gemini_monthly_budget_usd": 10.0,
}

DEFAULT_PREFIXES: List[Dict[str, Any]] = [
    {"code": "FUT", "modality": "Futebol de Campo", "color": "#10b981", "is_individual": 0,
     "examples": "FUT BRASILEIRO A, FUT COPA DO BRASIL, FUT PAULISTA",
     "keywords": "futebol,brasileirão,brasileiro,série a,serie a,série b,serie b,série c,série d,copa do brasil,paulista,carioca,gaúcho,mineiro,libertadores,sul-americana,champions,premier league,la liga,bundesliga,copa do mundo,seleção"},
    {"code": "VOL", "modality": "Vôlei de Quadra", "color": "#3b82f6", "is_individual": 0,
     "examples": "VOL SUPERLIGA M, VOL SUPERLIGA F, VOL NATIONS LEAGUE",
     "keywords": "vôlei,volei,superliga,nations league,vnl,cbv,sul-americano de vôlei,copa brasil vôlei"},
    {"code": "FSA", "modality": "Futsal", "color": "#06b6d4", "is_individual": 0,
     "examples": "FSA LIGA NACIONAL, FSA COPA DO BRASIL",
     "keywords": "futsal,lnf,liga nacional de futsal,cbfs,taça brasil futsal"},
    {"code": "BAS", "modality": "Basquete", "color": "#f97316", "is_individual": 0,
     "examples": "BAS NBB, BAS LBF",
     "keywords": "basquete,nbb,lbf,nba,wnba,euroliga,lnb,copa super 8,bcla"},
    {"code": "MTC", "modality": "Motociclismo", "color": "#ef4444", "is_individual": 1,
     "examples": "MTC MOTOGP, MTC MOTO1000GP",
     "keywords": "motogp,moto2,moto3,moto1000gp,superbike,motociclismo,motocross,sbk"},
    {"code": "AUT", "modality": "Automobilismo", "color": "#eab308", "is_individual": 1,
     "examples": "AUT STOCK CAR, AUT COPA TRUCK, AUT PORSCHE CUP",
     "keywords": "stock car,copa truck,porsche cup,fórmula 1,formula 1,f1,f2,f3,f4,indy,nascar,wec,endurance,automobilismo,rally,sertões"},
    {"code": "SRF", "modality": "Surfe", "color": "#0ea5e9", "is_individual": 1,
     "examples": "SRF WSL CT, SRF WSL CHALLENGER",
     "keywords": "surfe,surf,wsl,championship tour,challenger series,saquarema,pipeline"},
    {"code": "VOP", "modality": "Vôlei de Praia", "color": "#f59e0b", "is_individual": 0,
     "examples": "VOP CIRCUITO BRASILEIRO",
     "keywords": "vôlei de praia,volei de praia,circuito brasileiro de vôlei de praia,beach pro tour"},
    {"code": "SKT", "modality": "Skate", "color": "#a855f7", "is_individual": 1,
     "examples": "SKT STU NATIONAL",
     "keywords": "skate,stu,sls,street league,world skate,skateboarding"},
    {"code": "TEN", "modality": "Tênis de Campo", "color": "#84cc16", "is_individual": 0,
     "examples": "TEN RIO OPEN, TEN DAVIS CUP",
     "keywords": "tênis,tenis,rio open,davis cup,atp,wta,roland garros,wimbledon,us open,australian open,masters 1000"},
    {"code": "TEM", "modality": "Tênis de Campo (Alt.)", "color": "#65a30d", "is_individual": 0,
     "examples": "TEM OPEN BRASIL",
     "keywords": "tem,tenis masculino"},
    {"code": "TEP", "modality": "Beach Tennis", "color": "#14b8a6", "is_individual": 0,
     "examples": "TEP CIRCUITO MUNDIAL",
     "keywords": "beach tennis,bt400,sand series,itf beach"},
    {"code": "TMS", "modality": "Tênis de Mesa", "color": "#ec4899", "is_individual": 0,
     "examples": "TMS COPA DO BRASIL",
     "keywords": "tênis de mesa,tenis de mesa,wtt,cbtm,ping pong"},
]

DEFAULT_BROADCASTER_ALIASES: List[Dict[str, str]] = [
    {"alias": "sportv", "canonical": "SporTV"},
    {"alias": "sportv 1", "canonical": "SporTV"},
    {"alias": "sportv 2", "canonical": "SporTV 2"},
    {"alias": "sportv 3", "canonical": "SporTV 3"},
    {"alias": "sportv4k", "canonical": "SporTV"},
    {"alias": "ge tv", "canonical": "Ge TV"},
    {"alias": "ge.globo", "canonical": "ge.globo"},
    {"alias": "globoplay", "canonical": "Globoplay"},
    {"alias": "premiere clubes", "canonical": "Premiere"},
    {"alias": "premiere fc", "canonical": "Premiere"},
    {"alias": "premiere 2", "canonical": "Premiere"},
    {"alias": "premiere 3", "canonical": "Premiere"},
    {"alias": "cazetv", "canonical": "CazéTV"},
    {"alias": "caze tv", "canonical": "CazéTV"},
    {"alias": "canal goat", "canonical": "Canal GOAT"},
    {"alias": "goat", "canonical": "Canal GOAT"},
    {"alias": "disney plus", "canonical": "Disney+"},
    {"alias": "star+", "canonical": "Disney+"},
    {"alias": "star plus", "canonical": "Disney+"},
    {"alias": "espn brasil", "canonical": "ESPN"},
    {"alias": "espn 1", "canonical": "ESPN"},
    {"alias": "lnftv", "canonical": "LNF TV"},
    {"alias": "lnf tv", "canonical": "LNF TV"},
    {"alias": "nbb oficial", "canonical": "YouTube NBB"},
    {"alias": "tv globo", "canonical": "Globo"},
    {"alias": "rede globo", "canonical": "Globo"},
    {"alias": "ge", "canonical": "ge.globo"},
    {"alias": "band sports", "canonical": "BandSports"},
    {"alias": "tnt sports", "canonical": "TNT"},
    {"alias": "max", "canonical": "Max"},
    {"alias": "hbo max", "canonical": "Max"},
    {"alias": "amazon prime video", "canonical": "Prime Video"},
    {"alias": "prime video", "canonical": "Prime Video"},
    {"alias": "paramount plus", "canonical": "Paramount+"},
]

DEFAULT_YOUTUBE_CHANNELS: List[Dict[str, Any]] = [
    {"channel_id": "UCZiYbVptd3PVPf4f6eR6UaQ", "name": "CazéTV", "broadcaster": "CazéTV", "default_prefix": "FUT", "is_active": 1},
    {"channel_id": "UC_oToDrJ6uca7d1dFVBmLtg", "name": "Canal GOAT", "broadcaster": "Canal GOAT", "default_prefix": "FUT", "is_active": 1},
    {"channel_id": "UCBDt7m7iQrrz6PMFWfV5tGQ", "name": "LNF TV", "broadcaster": "LNF TV", "default_prefix": "FSA", "is_active": 1},
    {"channel_id": "UChEKXfUm_mYBmzeJHI8kMYg", "name": "NBB CAIXA (Oficial)", "broadcaster": "YouTube NBB", "default_prefix": "BAS", "is_active": 1},
    {"channel_id": "UCrkRKvn30Y7tzuyOBduzKXA", "name": "Stock Car Pro Series", "broadcaster": "YouTube Stock Car", "default_prefix": "AUT", "is_active": 1},
    {"channel_id": "UCas3I6sh_-cf6O2fI1FO9vQ", "name": "Canal Vôlei Brasil (CBV)", "broadcaster": "Canal Vôlei Brasil", "default_prefix": "VOL", "is_active": 1},
]

LEGACY_PLACEHOLDER_CHANNEL_IDS = {
    "UC4j1m_vL4qG_qfUu_5iRk4A": "UCZiYbVptd3PVPf4f6eR6UaQ",
    "UC3VzGZ5O6P8_mB_S2u4B9qQ": "UC_oToDrJ6uca7d1dFVBmLtg",
    "UCDz2vJq4v9_P-Kx7S7kQeUg": "UCBDt7m7iQrrz6PMFWfV5tGQ",
    "UCn-wQh7HhI6WvE4G3pL4YvA": "UChEKXfUm_mYBmzeJHI8kMYg",
}

DEFAULT_SOURCES: List[Dict[str, Any]] = [
    {
        "slug": "youtube_official",
        "name": "YouTube Data API v3 (Canais Oficiais)",
        "source_type": "youtube_api",
        "url": "https://www.googleapis.com/youtube/v3/search",
        "default_broadcaster": "",
        "default_prefix": "",
        "description": "Coleta streams encerradas (eventType=completed) dos canais oficiais cadastrados: CazéTV, Canal GOAT, LNF TV, NBB Oficial e outros.",
        "is_official": 1,
        "is_builtin": 1,
        "is_active": 1,
        "recipe_json": "{}",
    },
    {
        "slug": "cbf_official",
        "name": "CBF / DCO — Competições Oficiais",
        "source_type": "cbf_api",
        "url": "https://www.cbf.com.br/futebol-brasileiro/tabelas/campeonato-brasileiro/serie-a",
        "default_broadcaster": "",
        "default_prefix": "FUT",
        "description": "Séries A, B, C, D e Copa do Brasil diretamente da API oficial /api/cbf/jogos da CBF.",
        "is_official": 1,
        "is_builtin": 1,
        "is_active": 1,
        "recipe_json": "{}",
    },
    {
        "slug": "globo_epg",
        "name": "Grade EPG Globo (SporTV / Premiere / ge)",
        "source_type": "globo_epg",
        "url": "https://ge.globo.com/agenda/",
        "default_broadcaster": "SporTV",
        "default_prefix": "",
        "description": "Agenda oficial de transmissões dos canais SporTV, Premiere e Globo via ge.globo.com/agenda com fallback Playwright.",
        "is_official": 1,
        "is_builtin": 1,
        "is_active": 1,
        "recipe_json": "{}",
    },
    {
        "slug": "espn_epg",
        "name": "Grade EPG ESPN / Disney+",
        "source_type": "espn_epg",
        "url": "https://www.espn.com.br/programacao",
        "default_broadcaster": "ESPN",
        "default_prefix": "",
        "description": "Eventos esportivos transmitidos nos canais lineares ESPN e streaming Disney+ via API JSON / Playwright headless.",
        "is_official": 1,
        "is_builtin": 1,
        "is_active": 1,
        "recipe_json": "{}",
    },
]


@contextmanager
def get_conn():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_database() -> None:
    """Inicializa todas as tabelas e popula os dados canônicos iniciais se ausentes."""
    with get_conn() as conn:
        cur = conn.cursor()

        cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL,
                email TEXT,
                role TEXT NOT NULL DEFAULT 'operador',
                auth_type TEXT NOT NULL DEFAULT 'local',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                last_login TEXT
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                role TEXT NOT NULL,
                expires_at REAL NOT NULL
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS prefix_dictionary (
                code TEXT PRIMARY KEY,
                modality TEXT NOT NULL,
                color TEXT NOT NULL DEFAULT '#3b82f6',
                is_individual INTEGER NOT NULL DEFAULT 0,
                examples TEXT DEFAULT '',
                keywords TEXT DEFAULT ''
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS broadcaster_aliases (
                alias TEXT PRIMARY KEY,
                canonical TEXT NOT NULL
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS youtube_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                broadcaster TEXT NOT NULL,
                default_prefix TEXT DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                url TEXT NOT NULL,
                default_broadcaster TEXT DEFAULT '',
                default_prefix TEXT DEFAULT '',
                description TEXT DEFAULT '',
                user_instruction TEXT DEFAULT '',
                recipe_json TEXT NOT NULL DEFAULT '{}',
                is_official INTEGER NOT NULL DEFAULT 1,
                is_builtin INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                last_status TEXT DEFAULT 'never',
                last_run_at TEXT,
                last_latency_ms INTEGER DEFAULT 0,
                last_events_count INTEGER DEFAULT 0,
                last_error TEXT DEFAULT '',
                needs_relearn INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_date TEXT NOT NULL,
                event_date_iso TEXT NOT NULL,
                broadcaster TEXT NOT NULL,
                event_time TEXT NOT NULL,
                home_team TEXT NOT NULL,
                away_team TEXT NOT NULL DEFAULT '',
                championship TEXT NOT NULL,
                prefix_code TEXT NOT NULL DEFAULT 'FUT',
                source_slug TEXT DEFAULT '',
                source_name TEXT DEFAULT '',
                source_url TEXT DEFAULT '',
                raw_title TEXT DEFAULT '',
                dedup_key TEXT UNIQUE NOT NULL,
                is_reviewed INTEGER NOT NULL DEFAULT 0,
                is_manual INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                updated_by TEXT DEFAULT 'system'
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_events_date_iso ON events(event_date_iso)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_events_broadcaster ON events(broadcaster)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_events_prefix ON events(prefix_code)")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS collection_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trigger_type TEXT NOT NULL,
                triggered_by TEXT NOT NULL,
                target_date TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                duration_ms INTEGER DEFAULT 0,
                events_found INTEGER DEFAULT 0,
                events_inserted INTEGER DEFAULT 0,
                duplicates_skipped INTEGER DEFAULT 0,
                errors_count INTEGER DEFAULT 0,
                summary_json TEXT DEFAULT '{}'
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS ai_usage_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                operator TEXT NOT NULL,
                module TEXT NOT NULL,
                target TEXT NOT NULL,
                model_used TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0.0,
                cost_brl REAL NOT NULL DEFAULT 0.0,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                error_detail TEXT DEFAULT ''
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS event_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER,
                action TEXT NOT NULL,
                actor_username TEXT NOT NULL,
                summary TEXT NOT NULL,
                before_json TEXT DEFAULT '{}',
                after_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_created ON event_audit_log(created_at DESC)")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS discovered_sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug_key TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                channel_id TEXT DEFAULT '',
                category TEXT NOT NULL DEFAULT 'alternative', -- official | alternative
                discovery_kind TEXT NOT NULL DEFAULT 'web_site', -- web_site | youtube_channel
                default_broadcaster TEXT DEFAULT '',
                default_prefix TEXT DEFAULT '',
                strategy TEXT DEFAULT '',
                recipe_json TEXT DEFAULT '{}',
                confidence INTEGER DEFAULT 0,
                sample_events_count INTEGER DEFAULT 0,
                sample_events_json TEXT DEFAULT '[]',
                reason TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending', -- pending | approved | rejected
                discovered_at TEXT NOT NULL,
                reviewed_by TEXT DEFAULT '',
                reviewed_at TEXT DEFAULT ''
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_discovered_status ON discovered_sources(status)")

        # Migrações seguras de colunas novas para bancos já existentes (v1.0 -> v1.1)
        _ensure_column(cur, "events", "confirmed_sources", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_column(cur, "events", "confirmed_count", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(cur, "sources", "consecutive_failures", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(cur, "sources", "draft_recipe_json", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(cur, "sources", "draft_preview_count", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(cur, "sources", "draft_created_at", "TEXT NOT NULL DEFAULT ''")

        # Atualiza URLs migradas dos conectores nativos calibrados (Globo Agenda / CBF)
        cur.execute(
            "UPDATE sources SET url = 'https://ge.globo.com/agenda/' WHERE slug = 'globo_epg' AND url LIKE '%ge.globo.com/programacao%'"
        )
        cur.execute(
            "UPDATE sources SET url = 'https://www.cbf.com.br/futebol-brasileiro/tabelas/campeonato-brasileiro/serie-a' WHERE slug = 'cbf_official' AND url LIKE '%cbf.com.br/futebol-brasileiro/competicoes%'"
        )

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # Seed settings
        for key, val in DEFAULT_SETTINGS.items():
            cur.execute(
                "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(val, ensure_ascii=False), now),
            )

        # Seed prefixes
        for p in DEFAULT_PREFIXES:
            cur.execute(
                """INSERT OR IGNORE INTO prefix_dictionary
                   (code, modality, color, is_individual, examples, keywords)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (p["code"], p["modality"], p["color"], p["is_individual"], p["examples"], p["keywords"]),
            )

        # Seed broadcaster aliases
        for a in DEFAULT_BROADCASTER_ALIASES:
            cur.execute(
                "INSERT OR IGNORE INTO broadcaster_aliases (alias, canonical) VALUES (?, ?)",
                (a["alias"].lower(), a["canonical"]),
            )

        # Migração automática de Channel IDs placeholder do Blueprint para os IDs oficiais reais
        for old_cid, real_cid in LEGACY_PLACEHOLDER_CHANNEL_IDS.items():
            has_real = cur.execute("SELECT id FROM youtube_channels WHERE channel_id = ?", (real_cid,)).fetchone()
            if has_real:
                cur.execute("DELETE FROM youtube_channels WHERE channel_id = ?", (old_cid,))
            else:
                cur.execute("UPDATE youtube_channels SET channel_id = ? WHERE channel_id = ?", (real_cid, old_cid))

        # Seed YouTube channels
        for ch in DEFAULT_YOUTUBE_CHANNELS:
            cur.execute(
                """INSERT OR IGNORE INTO youtube_channels
                   (channel_id, name, broadcaster, default_prefix, is_active, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (ch["channel_id"], ch["name"], ch["broadcaster"], ch["default_prefix"], ch["is_active"], now),
            )

        # Seed builtin official sources
        for src in DEFAULT_SOURCES:
            cur.execute(
                """INSERT OR IGNORE INTO sources
                   (slug, name, source_type, url, default_broadcaster, default_prefix,
                    description, recipe_json, is_official, is_builtin, is_active, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    src["slug"], src["name"], src["source_type"], src["url"],
                    src["default_broadcaster"], src["default_prefix"], src["description"],
                    src["recipe_json"], src["is_official"], src["is_builtin"], src["is_active"],
                    now, now,
                ),
            )


def _ensure_column(cur: sqlite3.Cursor, table: str, column: str, col_def: str) -> None:
    cols = {r[1] for r in cur.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


def record_event_audit(
    conn: sqlite3.Connection,
    event_id: Optional[int],
    action: str,
    actor_username: str,
    summary: str,
    before_obj: Optional[Dict[str, Any]] = None,
    after_obj: Optional[Dict[str, Any]] = None,
) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """INSERT INTO event_audit_log (event_id, action, actor_username, summary, before_json, after_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            event_id,
            action,
            actor_username or "system",
            summary[:400],
            json.dumps(before_obj or {}, ensure_ascii=False),
            json.dumps(after_obj or {}, ensure_ascii=False),
            now,
        ),
    )


def get_all_settings() -> Dict[str, Any]:
    result = dict(DEFAULT_SETTINGS)
    try:
        with get_conn() as conn:
            rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
            for r in rows:
                try:
                    result[r["key"]] = json.loads(r["value_json"])
                except Exception:
                    result[r["key"]] = r["value_json"]
    except sqlite3.OperationalError:
        pass
    return result


def get_setting(key: str, default: Any = None) -> Any:
    settings = get_all_settings()
    return settings.get(key, default)


def update_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        for k, v in updates.items():
            if k in DEFAULT_SETTINGS:
                conn.execute(
                    """INSERT INTO settings (key, value_json, updated_at)
                       VALUES (?, ?, ?)
                       ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
                    (k, json.dumps(v, ensure_ascii=False), now),
                )
    return get_all_settings()


# --- Armazenamento Seguro de Segredos (fora do Git) ---

def _load_secrets_raw() -> Dict[str, str]:
    if SECRETS_FILE.exists():
        try:
            return json.loads(SECRETS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def get_secret(name: str, env_var: Optional[str] = None) -> str:
    import os
    if env_var:
        ev = os.environ.get(env_var, "").strip()
        if ev:
            return ev
    return _load_secrets_raw().get(name, "").strip()


def set_secret(name: str, value: str) -> None:
    if value is None:
        return
    clean = value.strip()
    if clean.startswith("****"):
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    data = _load_secrets_raw()
    data[name] = clean
    SECRETS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "********"
    return f"****{val[-4:]}"

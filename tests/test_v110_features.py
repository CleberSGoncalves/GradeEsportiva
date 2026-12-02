# tests/test_v110_features.py
import io
import json
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.app import app
from app.config import DEFAULT_ADMIN_USER, DEFAULT_ADMIN_PASS, CANONICAL_COLUMNS
from app.database import get_conn
from app.normalizer import normalize_event_record
from app.excel_exporter import build_canonical_workbook_bytes
from app.collectors.orchestrator import _insert_normalized_events, _expand_date_range
from app.collectors.epg_collector import _parse_ge_agenda_html


def _login_admin(client: TestClient) -> dict:
    r = client.post("/api/auth/login", json={"username": DEFAULT_ADMIN_USER, "password": DEFAULT_ADMIN_PASS})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_cross_validation_and_backfill_range():
    assert _expand_date_range("2026-03-20", "2026-03-22") == ["2026-03-20", "2026-03-21", "2026-03-22"]
    assert len(_expand_date_range("2026-03-01", "2026-03-30", max_days=14)) == 14

    with TestClient(app):
        e_globo = normalize_event_record({
            "DATA": "28/03/2026", "HORA": "16:00", "EMISSORA": "SporTV",
            "TIME CASA": "Palmeiras", "TIME VISITANTE": "Santos", "CAMPEONATO": "FUT BRASILEIRO A",
        }, source_slug="globo_epg", source_name="Globo Agenda")

        e_cbf = normalize_event_record({
            "DATA": "28/03/2026", "HORA": "16:00", "EMISSORA": "SporTV",
            "TIME CASA": "Palmeiras", "TIME VISITANTE": "Santos", "CAMPEONATO": "FUT BRASILEIRO A",
        }, source_slug="cbf_official", source_name="CBF Oficial")

        r1 = _insert_normalized_events([e_globo], actor="test")
        assert r1["inserted"] == 1
        r2 = _insert_normalized_events([e_cbf], actor="test")
        assert r2["duplicates"] == 1
        assert r2["cross_confirmed"] == 1

        with get_conn() as conn:
            row = conn.execute("SELECT confirmed_count, confirmed_sources FROM events WHERE dedup_key = ?", (e_globo["dedup_key"],)).fetchone()
            assert row["confirmed_count"] == 2
            srcs = json.loads(row["confirmed_sources"])
            assert "Globo Agenda" in srcs and "CBF Oficial" in srcs


def test_ge_agenda_parser_real_structure():
    fake_ge_html = '''
    <script>
      window.dataSportsSchedule = {
        sport: {
          "2026-03-29": {
            "championshipsAgenda": [
              {
                "championship": {"name": "Campeonato Brasileiro", "url": "https://ge.globo.com/futebol/brasileirao-serie-a/"},
                "past": [
                  {
                    "editorialData": {"url": "https://ge.globo.com/jogo/1"},
                    "match": {
                      "firstContestant": {"popularName": "Botafogo"},
                      "secondContestant": {"popularName": "Bahia"},
                      "startDate": "2026-03-29",
                      "startHour": "18:30:00",
                      "liveWatchSources": [{"name": "Premiere"}, {"name": "Cartola"}, {"name": "sportv"}]
                    }
                  }
                ],
                "now": [],
                "future": []
              }
            ]
          }
        }
      };
    </script>
    '''
    evs = _parse_ge_agenda_html(fake_ge_html, "2026-03-29", "https://ge.globo.com/agenda/")
    assert len(evs) == 2
    bcs = {e["EMISSORA"].lower() for e in evs}
    assert bcs == {"premiere", "sportv"}
    assert evs[0]["TIME CASA"] == "Botafogo"
    assert evs[0]["HORA"] == "18:30"


def test_import_excel_inline_bulk_audit_templates_self_heal():
    with TestClient(app) as client:
        ah = _login_admin(client)

        # 1. Importar Pasta1.xlsx histórica
        ev_a = normalize_event_record({
            "DATA": "27/03/2026", "EMISSORA": "Premiere", "HORA": "19:00",
            "TIME CASA": "Internacional", "TIME VISITANTE": "Grêmio", "CAMPEONATO": "FUT GAUCHO",
        })
        ev_b = normalize_event_record({
            "DATA": "27/03/2026", "EMISSORA": "ESPN", "HORA": "21:30",
            "TIME CASA": "Lakers", "TIME VISITANTE": "Celtics", "CAMPEONATO": "BAS NBA",
        })
        xlsx_bytes = build_canonical_workbook_bytes([ev_a, ev_b])

        imp = client.post(
            "/api/import/excel",
            headers=ah,
            files={"file": ("Pasta1.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert imp.status_code == 200
        assert imp.json()["imported"] == 2

        # Segunda importação igual bloqueia 100% duplicatas
        imp2 = client.post(
            "/api/import/excel",
            headers=ah,
            files={"file": ("Pasta1.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert imp2.json()["imported"] == 0
        assert imp2.json()["duplicates_skipped"] == 2

        # 2. Inline edit + Bulk actions + Export Selected
        ev_list = client.get("/api/events?date_from=2026-03-27&date_to=2026-03-27", headers=ah).json()["events"]
        ids = [e["id"] for e in ev_list]
        assert len(ids) == 2

        p_res = client.patch(f"/api/events/{ids[0]}/inline", headers=ah, json={"field": "event_time", "value": "19:15"})
        assert p_res.status_code == 200
        assert p_res.json()["event"]["event_time"] == "19:15"

        b_pend = client.post("/api/events/bulk", headers=ah, json={"action": "mark_pending", "ids": ids})
        assert b_pend.status_code == 200 and b_pend.json()["affected"] == 2

        b_upd = client.post("/api/events/bulk", headers=ah, json={"action": "update_fields", "ids": [ids[0]], "broadcaster": "SporTV"})
        assert b_upd.status_code == 200 and b_upd.json()["affected"] == 1

        exp_sel = client.post("/api/export/excel-selected", headers=ah, json={"ids": [ids[0]]})
        assert exp_sel.status_code == 200
        wb = load_workbook(io.BytesIO(exp_sel.content))
        assert [wb.active.cell(1, c).value for c in range(1, 7)] == CANONICAL_COLUMNS
        assert wb.active.max_row == 2

        # 3. Trilha de Auditoria
        aud = client.get("/api/audit/events?limit=20", headers=ah)
        assert aud.status_code == 200
        actions = [a["action"] for a in aud.json()["audits"]]
        assert "import_excel" in actions
        assert "inline_edit" in actions
        assert "bulk_update" in actions

        # 4. Templates 1-Clique + Live Browser Frame + Aprovação Auto-Cura
        tpl = client.get("/api/site-learner/templates", headers=ah)
        assert tpl.status_code == 200 and len(tpl.json()["templates"]) >= 5

        lf = client.get("/api/browser/live-frame", headers=ah)
        assert lf.status_code == 200 and "step" in lf.json()

        # Simula rascunho auto-curado e aprova em 1 clique
        with get_conn() as conn:
            cur = conn.execute(
                """INSERT INTO sources
                   (slug, name, source_type, url, recipe_json, draft_recipe_json, draft_preview_count,
                    is_official, is_builtin, is_active, needs_relearn, created_at, updated_at)
                   VALUES ('custom_heal_test', 'Fonte AutoCura', 'learned_recipe', 'http://example.com',
                           '{}', '{"strategy":"json_api","endpoint":"http://example.com/api"}', 5,
                           1, 0, 1, 1, '2026-03-27 10:00:00', '2026-03-27 10:00:00')"""
            )
            sid = cur.lastrowid

        ap = client.post(f"/api/sources/{sid}/approve-draft", headers=ah)
        assert ap.status_code == 200
        with get_conn() as conn:
            s_after = conn.execute("SELECT recipe_json, draft_recipe_json, needs_relearn FROM sources WHERE id = ?", (sid,)).fetchone()
            assert "json_api" in s_after["recipe_json"]
            assert s_after["draft_recipe_json"] == ""
            assert s_after["needs_relearn"] == 0

        # 5. Testa endpoint /api/events/cleanup-normalize removendo debates, RSNs EUA e corrigindo BAS
        with get_conn() as conn:
            conn.execute(
                """INSERT INTO events
                   (event_date, event_date_iso, broadcaster, event_time, home_team, away_team,
                    championship, prefix_code, source_slug, source_name, raw_title, dedup_key,
                    created_at, updated_at, updated_by, is_manual)
                   VALUES
                   ('30/11/2026','2026-11-30','CazéTV','13:54','A ÚLTIMA PROMETE! QUEM VAI ESCAPAR DO REBAIXAMENTO','',
                    'FUT GERAL CAZÉTV','FUT','youtube_official','YouTube','A ÚLTIMA PROMETE! QUEM VAI ESCAPAR DO REBAIXAMENTO? GERAL CAZÉTV','clean_k1','2026-12-01','2026-12-01','sys',0),
                   ('30/11/2026','2026-11-30','MavsTV','22:00','Dallas Mavericks','Boston Celtics',
                    'BAS NBA','BAS','espn_epg','ESPN','Dallas vs Boston','clean_k2','2026-12-01','2026-12-01','sys',0),
                   ('30/11/2026','2026-11-30','sportv','19:30','BRASIL','MÉXICO',
                    'FUT ELIMINATÓRIAS DA COPA DO MUNDO DE BASQUETE','FUT','youtube_official','YouTube','BRASIL X MÉXICO | ELIMINATÓRIAS DA COPA DO MUNDO DE BASQUETE','clean_k3','2026-12-01','2026-12-01','sys',0)"""
            )
        cl = client.post("/api/events/cleanup-normalize", headers=ah)
        assert cl.status_code == 200
        cdata = cl.json()
        assert cdata["removed_editorial"] >= 1
        assert cdata["removed_foreign"] >= 1
        assert cdata["updated"] >= 1
        with get_conn() as conn:
            bas_row = conn.execute("SELECT broadcaster, prefix_code, championship FROM events WHERE home_team = 'BRASIL' AND away_team = 'MÉXICO'").fetchone()
            assert bas_row["broadcaster"] == "SporTV"
            assert bas_row["prefix_code"] == "BAS"
            assert bas_row["championship"].startswith("BAS ")


def test_v122_live_api_telemetry_and_update_alias():
    from app.collectors.base import update_live_api_frame, reset_live_browser_frame

    with TestClient(app) as client:
        ah = _login_admin(client)

        # 1. Modo API no Monitor Visual do Robô (sem exibir tela 404 do Playwright)
        reset_live_browser_frame()
        update_live_api_frame(
            provider="ESPN / Disney+ API",
            site_name="site.api.espn.com (NBA, Futebol)",
            endpoint="https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
            step="API ESPN respondeu HTTP 200 com 8 evento(s).",
            http_status=200,
            items_found=8,
            samples=["Lakers x Celtics (22:00 — ESPN)", "Nuggets x Heat (21:00 — Disney+)"],
        )
        lf = client.get("/api/browser/live-frame", headers=ah)
        assert lf.status_code == 200
        frame = lf.json()
        assert frame["mode"] == "api"
        assert frame["provider"] == "ESPN / Disney+ API"
        assert frame["http_status"] == 200
        assert frame["items_found"] == 8
        assert frame["screenshot_b64"] == ""
        assert len(frame["samples"]) == 2

        # 2. Alias /api/system/update (compatibilidade Monitor_Servicos) e header Cache-Control
        idx = client.get("/")
        assert idx.status_code == 200
        assert "no-cache" in idx.headers.get("cache-control", "").lower()

        # Sem login deve retornar 401 na rota alias /api/system/update
        r_unauth = client.post("/api/system/update")
        assert r_unauth.status_code == 401

        # 3. Higienizar Base corrige TIME CASA sujo do YouTube já persistido no SQLite
        with get_conn() as conn:
            conn.execute(
                """INSERT INTO events
                   (event_date, event_date_iso, broadcaster, event_time, home_team, away_team,
                    championship, prefix_code, source_slug, source_name, raw_title, dedup_key,
                    created_at, updated_at, updated_by, is_manual)
                   VALUES
                   ('01/12/2026','2026-12-01','CazéTV','23:07','TÊNIS DE MESA (SOM AMBIENTE): BRASIL','SUÉCIA',
                    'TMS COPA DO MUNDO POR EQUIPES MISTAS','TMS','youtube_official','YouTube',
                    'TÊNIS DE MESA (SOM AMBIENTE): BRASIL X SUÉCIA | COPA DO MUNDO POR EQUIPES MISTAS',
                    'clean_v123_tms','2026-12-02','2026-12-02','sys',0)"""
            )
        cl = client.post("/api/events/cleanup-normalize", headers=ah)
        assert cl.status_code == 200
        with get_conn() as conn:
            tms_row = conn.execute(
                "SELECT home_team, away_team, championship FROM events WHERE event_date_iso = '2026-12-01' AND event_time = '23:07' AND broadcaster = 'CazéTV'"
            ).fetchone()
            assert tms_row is not None
            assert tms_row["home_team"] == "BRASIL"
            assert tms_row["away_team"] == "SUÉCIA"
            assert tms_row["championship"] == "TMS COPA DO MUNDO POR EQUIPES MISTAS"

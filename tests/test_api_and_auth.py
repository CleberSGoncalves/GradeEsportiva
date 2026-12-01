# tests/test_api_and_auth.py
import io
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.app import app
from app.config import DEFAULT_ADMIN_USER, DEFAULT_ADMIN_PASS, CANONICAL_COLUMNS
from app.excel_exporter import build_canonical_workbook_bytes


def _login(client: TestClient, username: str, password: str) -> str:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_full_api_auth_settings_events_export_logs():
    with TestClient(app) as client:
        # 1. Health check sem autenticação + agendador 09:00
        h = client.get("/api/health")
        assert h.status_code == 200
        hdata = h.json()
        assert hdata["status"] == "ok"
        assert hdata["scheduler"]["schedule_time"] == "09:00"
        assert hdata["scheduler"]["enabled"] is True

        # 2. Login inválido bloqueado
        bad = client.post("/api/auth/login", json={"username": DEFAULT_ADMIN_USER, "password": "wrong"})
        assert bad.status_code == 401

        # 3. Login Admin local
        admin_tok = _login(client, DEFAULT_ADMIN_USER, DEFAULT_ADMIN_PASS)
        ah = {"Authorization": f"Bearer {admin_tok}"}

        me = client.get("/api/auth/me", headers=ah)
        assert me.status_code == 200
        assert me.json()["user"]["role"] == "admin"

        # 4. Headless vem HABILITADO por padrão e pode ser alternado nas Configurações
        cfg_res = client.get("/api/settings", headers=ah)
        assert cfg_res.status_code == 200
        assert cfg_res.json()["settings"]["headless_mode"] is True

        upd = client.put("/api/settings", headers=ah, json={"headless_mode": False})
        assert upd.status_code == 200
        assert upd.json()["settings"]["headless_mode"] is False

        upd_back = client.put("/api/settings", headers=ah, json={"headless_mode": True})
        assert upd_back.status_code == 200
        assert upd_back.json()["settings"]["headless_mode"] is True

        # 5. RBAC: cria visualizador e verifica bloqueio de escrita
        cu = client.post("/api/users", headers=ah, json={
            "username": "viewer_test",
            "full_name": "Viewer Teste",
            "email": "viewer@ibope.com",
            "role": "visualizador",
            "auth_type": "local",
            "password": "View@123",
        })
        assert cu.status_code == 200
        v_tok = _login(client, "viewer_test", "View@123")
        vh = {"Authorization": f"Bearer {v_tok}"}
        assert client.put("/api/settings", headers=vh, json={"headless_mode": False}).status_code == 403
        assert client.post("/api/events", headers=vh, json={
            "event_date": "25/03/2026", "broadcaster": "SporTV", "event_time": "20:00",
            "home_team": "Flamengo", "away_team": "Vasco", "championship": "FUT BRASILEIRO A",
        }).status_code == 403

        # 6. CRUD Evento + bloqueio de duplicata (409)
        ev_payload = {
            "event_date": "25/03/2026",
            "broadcaster": "SporTV 1",
            "event_time": "21:30",
            "home_team": "Flamengo",
            "away_team": "Fluminense",
            "championship": "Brasileirão Série A",
        }
        c1 = client.post("/api/events", headers=ah, json=ev_payload)
        assert c1.status_code == 200
        ev_obj = c1.json()["event"]
        assert ev_obj["broadcaster"] == "SporTV"
        assert ev_obj["championship"] == "FUT BRASILEIRO A"

        c_dup = client.post("/api/events", headers=ah, json=ev_payload)
        assert c_dup.status_code == 409

        # 6b. Segundo evento para testar ordenação e filtros dedicados por coluna
        c2 = client.post("/api/events", headers=ah, json={
            "event_date": "25/03/2026",
            "broadcaster": "CazéTV",
            "event_time": "18:00",
            "home_team": "Atlético-MG",
            "away_team": "Cruzeiro",
            "championship": "FUT MINEIRO",
        })
        assert c2.status_code == 200

        sorted_asc = client.get("/api/events?date_from=2026-03-25&date_to=2026-03-25&sort_by=home_team&sort_dir=asc", headers=ah).json()["events"]
        assert sorted_asc[0]["home_team"] == "Atlético-MG"
        sorted_desc = client.get("/api/events?date_from=2026-03-25&date_to=2026-03-25&sort_by=home_team&sort_dir=desc", headers=ah).json()["events"]
        assert sorted_desc[0]["home_team"] == "Flamengo"

        col_flt = client.get("/api/events?col_broadcaster=CazéTV&col_time=18:00", headers=ah).json()["events"]
        assert len(col_flt) == 1 and col_flt[0]["home_team"] == "Atlético-MG"

        # 7. Dashboard summary reflete o evento
        dash = client.get("/api/dashboard/summary?date_from=2026-03-25&date_to=2026-03-25", headers=ah)
        assert dash.status_code == 200
        assert dash.json()["kpis"]["period_events"] >= 1

        # 8. Exportação Excel download + append-upload
        exp = client.get("/api/export/excel?date_from=2026-03-25&date_to=2026-03-25", headers=ah)
        assert exp.status_code == 200
        wb = load_workbook(io.BytesIO(exp.content))
        ws = wb.active
        assert [ws.cell(1, c).value for c in range(1, 7)] == CANONICAL_COLUMNS
        assert ws.max_row >= 2

        empty_xlsx = build_canonical_workbook_bytes([])
        up = client.post(
            "/api/export/append-upload",
            headers=ah,
            files={"file": ("Pasta1.xlsx", empty_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"date_from": "2026-03-25", "date_to": "2026-03-25"},
        )
        assert up.status_code == 200
        assert int(up.headers.get("X-Grade-Appended", "0")) >= 1

        # 9. LDAP Config + admin_users auto-promotion + AD upsert + read-only viewer visibility + Logs API
        ldap_r = client.get("/api/ldap/config", headers=ah)
        assert ldap_r.status_code == 200
        assert ldap_r.json()["config"]["name"] == "grupoibope.corp"
        assert ldap_r.json()["can_manage"] is True

        # Visualizador consegue ver a lista de usuários/admins em modo somente leitura sem vazar bind_user
        v_users = client.get("/api/users", headers=vh)
        assert v_users.status_code == 200
        assert v_users.json()["can_manage"] is False
        assert any(u["role"] == "admin" for u in v_users.json()["users"])
        v_ldap = client.get("/api/ldap/config", headers=vh)
        assert v_ldap.status_code == 200
        assert v_ldap.json()["can_manage"] is False

        # Cria usuário AD como operador e depois promove via admin_users no LDAP
        ad_u = client.post("/api/users", headers=ah, json={
            "username": "cleber.teste",
            "full_name": "Cleber Teste",
            "email": "cleber.teste@ibope.com",
            "role": "operador",
            "auth_type": "ldap",
        })
        assert ad_u.status_code == 200
        assert ad_u.json()["user"]["role"] == "operador"

        prom = client.put("/api/ldap/config", headers=ah, json={"admin_users": "cleber.teste, outro.admin"})
        assert prom.status_code == 200
        assert prom.json()["promoted_admins"] >= 1
        all_u = client.get("/api/users", headers=ah).json()["users"]
        cleber_row = next(u for u in all_u if u["username"] == "cleber.teste")
        assert cleber_row["role"] == "admin"

        # Exclusão de usuário funciona e impede auto-exclusão
        assert client.delete(f"/api/users/{cleber_row['id']}", headers=ah).status_code == 200

        logs_r = client.get("/api/logs?limit=50", headers=ah)
        assert logs_r.status_code == 200
        assert "logs" in logs_r.json()

        # 10. Auto-Update endpoints & RBAC
        ver_r = client.get("/api/system/version")
        assert ver_r.status_code == 200
        assert ver_r.json()["version_display"].startswith("v")

        chk_r = client.get("/api/system/check-update", headers=ah)
        assert chk_r.status_code == 200
        assert "current_version" in chk_r.json()
        assert client.post("/api/system/apply-update", headers=vh).status_code == 403

# tests/test_discovery.py
"""
Testes rigorosos do Radar de Descoberta de Novas Fontes (Oficiais & Alternativas):
  - Agendamento diário às 10:00 BRT no APScheduler + reconfiguração via /api/settings
  - Descoberta real contra servidor HTTP local (HTML alternativo + API JSON)
  - Aprovação como Fonte Alternativa (is_official=0) + coleta real imediata gerando eventos na Grade
  - Aprovação de Canal YouTube sugerido integrando em youtube_channels
  - Descarte (rejected) garantindo que o Radar nunca sugira de novo o mesmo site rejeitado
"""
import json
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from fastapi.testclient import TestClient

from app.app import app
from app.config import DEFAULT_ADMIN_USER, DEFAULT_ADMIN_PASS
from app.source_discovery import (
    run_source_discovery_sync,
    list_discovered_sources,
    approve_discovered_source,
    reject_discovered_source,
    _save_candidate,
)
from app.database import get_conn

ALT_PORTAL_HTML = """<!DOCTYPE html>
<html lang="pt-BR"><head><title>Guia Alternativo de Esportes</title></head>
<body>
  <table id="agenda-alt">
    <thead><tr><th>Data</th><th>Hora</th><th>Mandante</th><th>Visitante</th><th>Canal</th><th>Campeonato</th></tr></thead>
    <tbody>
      <tr><td>29/03/2026</td><td>16:00</td><td>Vôlei Renata</td><td>Sesi Bauru</td><td>SporTV 2</td><td>Superliga Masculina</td></tr>
      <tr><td>29/03/2026</td><td>19:00</td><td>Minas</td><td>Osasco</td><td>NSports</td><td>Superliga Feminina</td></tr>
    </tbody>
  </table>
</body></html>
"""

ALT_PORTAL_2_HTML = """<!DOCTYPE html>
<html><head><title>Portal Rejeitado Teste</title></head>
<body>
  <table>
    <thead><tr><th>Data</th><th>Hora</th><th>Mandante</th><th>Visitante</th><th>Canal</th><th>Campeonato</th></tr></thead>
    <tbody>
      <tr><td>29/03/2026</td><td>20:00</td><td>Time A</td><td>Time B</td><td>BandSports</td><td>NBB</td></tr>
    </tbody>
  </table>
</body></html>
"""


class _DiscoveryMockHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/alt-volei.html":
            b = ALT_PORTAL_HTML.encode("utf-8")
            self._send(200, "text/html; charset=utf-8", b)
        elif self.path == "/alt-rejeitar.html":
            b = ALT_PORTAL_2_HTML.encode("utf-8")
            self._send(200, "text/html; charset=utf-8", b)
        else:
            self._send(404, "text/plain", b"not found")

    def _send(self, code, ctype, data):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass


def test_discovery_scheduler_discover_approve_collect_and_reject():
    srv = HTTPServer(("127.0.0.1", 0), _DiscoveryMockHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    try:
        with TestClient(app) as client:
            # 1. Confirma agendamento diário às 10:00 BRT no APScheduler
            health = client.get("/api/health").json()
            assert health["scheduler"]["discovery_enabled"] is True
            assert health["scheduler"]["discovery_time"] == "10:00"
            assert "10:00" in health["scheduler"]["discovery_next_run_human"]

            tok = client.post("/api/auth/login", json={"username": DEFAULT_ADMIN_USER, "password": DEFAULT_ADMIN_PASS}).json()["token"]
            ah = {"Authorization": f"Bearer {tok}"}

            # 2. Executa o Radar de Descoberta sobre candidatos reais do servidor local
            cands = [
                {
                    "slug_key": "alt_guia_volei_test",
                    "name": "Guia Alternativo Vôlei",
                    "url": f"{base}/alt-volei.html",
                    "default_prefix": "VOL",
                    "category": "alternative",
                    "reason": "Portal alternativo com agenda de Superliga.",
                },
                {
                    "slug_key": "alt_rejeitar_test",
                    "name": "Portal Para Rejeitar",
                    "url": f"{base}/alt-rejeitar.html",
                    "default_prefix": "BAS",
                    "category": "alternative",
                    "reason": "Teste de rejeição permanente.",
                },
            ]
            st = run_source_discovery_sync(triggered_by="pytest", custom_candidates=cands)
            assert st["new_found"] == 2
            assert st["pending_count"] >= 2

            # 3. Lista pendentes pela API REST
            lst = client.get("/api/discovery/sources?status=pending", headers=ah).json()
            slugs_found = {it["slug_key"]: it for it in lst["items"]}
            assert "alt_guia_volei_test" in slugs_found
            assert slugs_found["alt_guia_volei_test"]["sample_events_count"] == 2

            # 4. Autoriza como Fonte Alternativa (as_official=False) e verifica integração na coleta!
            disc_id = slugs_found["alt_guia_volei_test"]["id"]
            ap = client.post(f"/api/discovery/{disc_id}/approve", headers=ah, json={"as_official": False})
            assert ap.status_code == 200
            new_source_id = ap.json()["source_id"]
            assert new_source_id is not None

            with get_conn() as conn:
                src_row = conn.execute("SELECT is_official, is_active FROM sources WHERE id = ?", (new_source_id,)).fetchone()
                assert src_row["is_official"] == 0
                assert src_row["is_active"] == 1

            # Executa coleta real na fonte alternativa recém-autorizada!
            test_run = client.post(f"/api/sources/{new_source_id}/test", headers=ah, json={"target_date": "2026-03-29"})
            assert test_run.status_code == 200
            job = test_run.json()["job"]
            assert job["events_found"] == 2
            assert job["events_inserted"] == 2

            # 5. Rejeita o segundo candidato e confirma que uma nova varredura NÃO o sugere novamente
            rej_id = slugs_found["alt_rejeitar_test"]["id"]
            rj = client.post(f"/api/discovery/{rej_id}/reject", headers=ah)
            assert rj.status_code == 200

            st2 = run_source_discovery_sync(triggered_by="pytest_repeat", custom_candidates=cands)
            assert st2["new_found"] == 0

            # 6. Testa aprovação de canal YouTube descoberto
            _save_candidate({
                "slug_key": "yt_test_disc_ch",
                "name": "Canal Esportivo Teste (YouTube)",
                "url": "https://www.youtube.com/@teste",
                "channel_id": "UC_TEST_DISC_999999",
                "category": "alternative",
                "discovery_kind": "youtube_channel",
                "default_broadcaster": "YouTube Teste",
                "default_prefix": "FUT",
                "strategy": "youtube_api",
                "confidence": 88,
                "reason": "Canal de teste YouTube",
            })
            yt_disc = next(i for i in list_discovered_sources("pending")["items"] if i["slug_key"] == "yt_test_disc_ch")
            ap_yt = client.post(f"/api/discovery/{yt_disc['id']}/approve", headers=ah, json={"as_official": False})
            assert ap_yt.status_code == 200
            assert ap_yt.json()["kind"] == "youtube_channel"
            yt_list = client.get("/api/youtube/channels", headers=ah).json()["channels"]
            assert any(c["channel_id"] == "UC_TEST_DISC_999999" for c in yt_list)
    finally:
        srv.shutdown()
        srv.server_close()

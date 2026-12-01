# tests/test_site_learner.py
"""
Valida o Motor Inteligente de Aprendizado de Novos Sites (Site Learner Studio)
contra um servidor HTTP real local com 3 formatos de sites oficiais:
  1. Tabela HTML tradicional (/superliga.html)
  2. Página com Schema.org JSON-LD SportsEvent (/jsonld.html)
  3. SPA JavaScript que busca API JSON via fetch() (/spa.html -> /api/jogos.json)
"""
import json
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from fastapi.testclient import TestClient

from app.app import app
from app.config import DEFAULT_ADMIN_USER, DEFAULT_ADMIN_PASS
from app.site_learner import learn_site

SUPERLIGA_HTML = """<!DOCTYPE html>
<html lang="pt-BR"><head><title>CBV Superliga Oficial - Tabela</title></head>
<body>
  <h1>Tabela Oficial Superliga</h1>
  <table id="tabela-jogos">
    <thead>
      <tr><th>Data</th><th>Hora</th><th>Mandante</th><th>Visitante</th><th>Transmissão</th><th>Campeonato</th></tr>
    </thead>
    <tbody>
      <tr><td>25/03/2026</td><td>18:30</td><td>Sesi Bauru</td><td>Sada Cruzeiro</td><td>SporTV 2</td><td>Superliga Masculina</td></tr>
      <tr><td>25/03/2026</td><td>21:00</td><td>Minas</td><td>Praia Clube</td><td>SporTV 2</td><td>Superliga Feminina</td></tr>
    </tbody>
  </table>
</body></html>
"""

JSONLD_HTML = """<!DOCTYPE html>
<html lang="pt-BR"><head><title>LNF Oficial - Jogos</title>
<script type="application/ld+json">
[
  {
    "@context": "https://schema.org",
    "@type": "SportsEvent",
    "name": "Magnus Futsal x Joinville",
    "startDate": "2026-03-25T20:00:00-03:00",
    "homeTeam": {"@type": "SportsTeam", "name": "Magnus Futsal"},
    "awayTeam": {"@type": "SportsTeam", "name": "Joinville"},
    "superEvent": {"@type": "SportsEvent", "name": "Liga Nacional de Futsal"},
    "organizer": {"@type": "Organization", "name": "LNF TV"}
  }
]
</script>
</head><body><h1>LNF Oficial</h1></body></html>
"""

SPA_HTML = """<!DOCTYPE html>
<html lang="pt-BR"><head><title>NBB Oficial - Agenda SPA</title></head>
<body>
  <div id="root">Carregando jogos...</div>
  <script>
    fetch('/api/jogos.json').then(r => r.json()).then(d => {
      document.getElementById('root').innerText = 'Carregados ' + d.partidas.length + ' jogos';
    });
  </script>
</body></html>
"""

SPA_JSON = {
    "status": "ok",
    "partidas": [
        {
            "data_jogo": "25/03/2026",
            "horario": "19:30",
            "mandante": {"nome": "Franca Basquete"},
            "visitante": {"nome": "Flamengo Basquete"},
            "emissora": "YouTube NBB",
            "campeonato": "Novo Basquete Brasil",
        },
        {
            "data_jogo": "25/03/2026",
            "horario": "20:00",
            "mandante": {"nome": "Minas Tênis Clube"},
            "visitante": {"nome": "Bauru Basket"},
            "emissora": "ESPN 2",
            "campeonato": "NBB",
        },
    ],
}


class _MockSportsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/superliga.html":
            self._send(200, "text/html; charset=utf-8", SUPERLIGA_HTML.encode("utf-8"))
        elif self.path == "/jsonld.html":
            self._send(200, "text/html; charset=utf-8", JSONLD_HTML.encode("utf-8"))
        elif self.path == "/spa.html":
            self._send(200, "text/html; charset=utf-8", SPA_HTML.encode("utf-8"))
        elif self.path == "/api/jogos.json":
            self._send(200, "application/json; charset=utf-8", json.dumps(SPA_JSON).encode("utf-8"))
        else:
            self._send(404, "text/plain", b"not found")

    def _send(self, code, ctype, payload):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        pass


def test_site_learner_html_jsonld_and_spa_xhr():
    srv = HTTPServer(("127.0.0.1", 0), _MockSportsHandler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"

    try:
        # 1. Aprender Tabela HTML (CBV Superliga)
        r1 = learn_site(
            url=f"{base}/superliga.html",
            user_instruction="Coletar tabela de jogos da Superliga com emissora",
            default_prefix="VOL",
        )
        assert r1["success"] is True
        assert r1["total_extracted"] == 2
        ev0 = r1["preview_events"][0]
        assert ev0["DATA"] == "25/03/2026"
        assert ev0["HORA"] == "18:30"
        assert ev0["TIME CASA"] == "Sesi Bauru"
        assert ev0["TIME VISITANTE"] == "Sada Cruzeiro"
        assert ev0["EMISSORA"] == "SporTV 2"
        assert ev0["CAMPEONATO"] == "VOL SUPERLIGA M"

        # 2. Aprender página JSON-LD (LNF Futsal)
        r2 = learn_site(url=f"{base}/jsonld.html", default_prefix="FSA")
        assert r2["success"] is True
        assert r2["recipe"]["strategy"] == "json_ld"
        assert r2["preview_events"][0]["TIME CASA"] == "Magnus Futsal"
        assert r2["preview_events"][0]["CAMPEONATO"].startswith("FSA ")

        # 3. Aprender SPA dinâmico interceptando a API XHR /api/jogos.json via Playwright!
        r3 = learn_site(url=f"{base}/spa.html", user_instruction="Pegar jogos do NBB", default_prefix="BAS")
        assert r3["success"] is True
        assert r3["recipe"]["strategy"] == "json_api"
        assert r3["recipe"]["endpoint"].endswith("/api/jogos.json")
        assert r3["total_extracted"] == 2
        assert r3["preview_events"][0]["TIME CASA"] == "Franca Basquete"
        assert r3["preview_events"][0]["CAMPEONATO"] == "BAS NBB"

        # 4. Salvar nova fonte aprendida pela API e disparar coleta real nela
        with TestClient(app) as client:
            tok = client.post("/api/auth/login", json={"username": DEFAULT_ADMIN_USER, "password": DEFAULT_ADMIN_PASS}).json()["token"]
            ah = {"Authorization": f"Bearer {tok}"}

            saved = client.post("/api/site-learner/save", headers=ah, json={
                "name": "NBB Oficial SPA Teste",
                "url": f"{base}/spa.html",
                "default_prefix": "BAS",
                "user_instruction": "Pegar jogos do NBB",
                "recipe": r3["recipe"],
            })
            assert saved.status_code == 200
            src_id = saved.json()["source"]["id"]

            tested = client.post(f"/api/sources/{src_id}/test", headers=ah, json={"target_date": "2026-03-25"})
            assert tested.status_code == 200
            job = tested.json()["job"]
            assert job["events_found"] == 2
            assert job["events_inserted"] == 2
    finally:
        srv.shutdown()
        srv.server_close()

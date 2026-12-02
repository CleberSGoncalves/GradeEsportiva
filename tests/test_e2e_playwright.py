# tests/test_e2e_playwright.py
"""
Teste E2E completo em navegador real (Chromium via Playwright).
Valida:
  - Login pelo formulário web
  - Zero exceções ou erros no console JavaScript
  - Navegação fluida por todas as 4 abas sem sobreposição de elementos na navbar
  - Criação de evento pelo modal + atualização de KPIs e gráficos
  - Site Learner Studio aprendendo site real via interface + salvamento
  - Aba Configurações: toggle Headless (ON por padrão) alternando badge no topo
  - Aba Central de Logs renderizando logs em tempo real
  - Download real de arquivo Excel .xlsx canônico
"""
import socket
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from app.app import app
from app.config import DEFAULT_ADMIN_USER, DEFAULT_ADMIN_PASS


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


MOCK_SITE_HTML = """<!DOCTYPE html>
<html><head><title>Stock Car Oficial - Etapas</title></head>
<body>
  <table id="corridas">
    <thead><tr><th>Data</th><th>Hora</th><th>Piloto</th><th>Emissora</th><th>Campeonato</th></tr></thead>
    <tbody>
      <tr><td>26/03/2026</td><td>12:10</td><td>Gabriel Casagrande</td><td>BandSports</td><td>Stock Car</td></tr>
    </tbody>
  </table>
</body></html>
"""


class _MockPageHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        b = MOCK_SITE_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def live_server_url():
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    th = threading.Thread(target=server.run, daemon=True)
    th.start()

    import urllib.request
    base_url = f"http://127.0.0.1:{port}"
    for _ in range(40):
        try:
            with urllib.request.urlopen(f"{base_url}/api/health", timeout=1) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.25)
    yield base_url
    server.should_exit = True
    th.join(timeout=5)


def test_e2e_dashboard_full_flow(live_server_url):
    mock_srv = HTTPServer(("127.0.0.1", 0), _MockPageHandler)
    mock_port = mock_srv.server_address[1]
    threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
    mock_url = f"http://127.0.0.1:{mock_port}/stockcar.html"

    console_errors = []
    page_errors = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
            page = context.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # 1. Acessa Dashboard e faz login
            page.goto(live_server_url, wait_until="networkidle")
            assert page.locator("#loginOverlay").is_visible()
            page.fill("#loginUser", DEFAULT_ADMIN_USER)
            page.fill("#loginPass", DEFAULT_ADMIN_PASS)
            page.click("#btnLoginSubmit")

            page.wait_for_selector("#appShell:not(.hidden)", timeout=8000)
            assert "Headless ON" in page.locator("#navHeadlessBadge").inner_text()
            assert page.locator("#btnVersionUpdate").is_visible()

            # 1b. Valida modal de Auto-Update clicando no botão de versão na página inicial
            page.click("#btnVersionUpdate")
            page.wait_for_selector("#modalUpdate:not(.hidden)", timeout=6000)
            assert "v1." in page.locator("#updLocalVersion").inner_text()
            page.locator("#modalUpdate button:has-text('Fechar')").click()
            page.wait_for_selector("#modalUpdate", state="hidden", timeout=4000)

            # 2. Valida ausência de sobreposição nos botões da Navbar
            nav_boxes = page.locator(".nav-tab").evaluate_all(
                "els => els.map(e => { const r = e.getBoundingClientRect(); return {l: r.left, r: r.right, t: r.top, b: r.bottom}; })"
            )
            for i in range(len(nav_boxes) - 1):
                assert nav_boxes[i]["r"] <= nav_boxes[i + 1]["l"] + 1, "Botões da navbar sobrepostos!"

            # 3. Cria novo evento pelo Modal e verifica na tabela canônica
            page.click("button[data-preset='all']")
            page.click("#btnOpenNewEvent")
            page.fill("#evDate", "26/03/2026")
            page.fill("#evTime", "20:30")
            page.fill("#evBroadcaster", "Premiere")
            page.fill("#evChampionship", "FUT COPA DO BRASIL")
            page.fill("#evHome", "São Paulo")
            page.fill("#evAway", "Grêmio")
            page.click("#btnSaveEvent")
            page.wait_for_selector("text=São Paulo", timeout=6000)
            assert "FUT" in page.locator("#eventsTableBody").inner_text()

            # 3b. Valida ordenação clicável e filtro por coluna no grid principal
            page.click("#eventsGridTable th[data-sort='home_team']")
            assert "▲" in page.locator("#eventsGridTable th[data-sort='home_team']").inner_text()
            page.click("#eventsGridTable th[data-sort='home_team']")
            assert "▼" in page.locator("#eventsGridTable th[data-sort='home_team']").inner_text()

            page.fill("#colFilterHome", "sao paulo")
            page.wait_for_timeout(200)
            assert "São Paulo" in page.locator("#eventsTableBody").inner_text()
            page.fill("#colFilterHome", "TIME_INEXISTENTE_XYZ")
            page.wait_for_timeout(200)
            assert "Nenhum evento corresponde" in page.locator("#eventsTableBody").inner_text()
            page.click("#btnClearColFilters")
            page.wait_for_selector("#eventsTableBody >> text=São Paulo", timeout=4000)

            # 3c. Valida Seleção em Lote, Auditoria e Modal Coletar com Backfill + Monitor Visual
            page.locator(".row-select-chk").first.check()
            page.wait_for_selector("#bulkActionBar:not(.hidden)", timeout=4000)
            page.click("#btnBulkReview")
            page.wait_for_timeout(300)

            page.click("#btnOpenAuditModal")
            page.wait_for_selector("#modalAudit:not(.hidden)", timeout=5000)
            page.wait_for_selector("#auditTableBody tr", timeout=5000)
            page.locator("#modalAudit button:has-text('Fechar')").click()

            page.click("#btnOpenCollectModal")
            page.wait_for_selector("#collectTargetDateEnd", timeout=4000)
            page.check("#chkShowLiveScreen")
            page.wait_for_selector("#liveBrowserPanel:not(.hidden)", timeout=4000)
            assert page.locator("#liveApiCard").count() == 1
            page.locator("#modalCollect button:has-text('Fechar')").click()

            # 4. Aba 2: Fontes & Site Learner Studio (Radar 10h + Templates 1-Clique + aprendizado real)
            page.click("button[data-tab='sources']")
            page.wait_for_selector("#tab-sources:not(.hidden)")
            assert "10:00" in page.locator("#discScheduleBadge").inner_text()
            assert page.locator("#btnRunDiscovery").is_visible()
            page.wait_for_selector(".template-chip", timeout=5000)
            page.locator(".template-chip").first.click()
            assert page.locator("#learnerUrl").input_value().startswith("http")
            page.fill("#learnerUrl", mock_url)
            page.fill("#learnerName", "Stock Car Oficial E2E")
            page.fill("#learnerInstruction", "Coletar corridas da Stock Car")
            page.click("#btnAnalyzeSite")
            page.wait_for_selector("#learnerResultBox:not(.hidden)", timeout=10000)
            assert "Gabriel Casagrande" in page.locator("#learnerPreviewBody").inner_text()
            page.click("#btnSaveLearnedSite")
            page.wait_for_selector("#sourcesGrid >> text=Stock Car Oficial E2E", timeout=8000)

            # 5. Aba 3: Central de Logs
            page.click("button[data-tab='logs']")
            page.wait_for_selector("#tab-logs:not(.hidden)")
            page.wait_for_selector(".log-line", timeout=6000)
            assert page.locator(".log-line").count() > 0

            # 6. Aba 4: Configurações — Headless ON por padrão e alternável
            page.click("button[data-tab='settings']")
            page.wait_for_selector("#tab-settings:not(.hidden)")
            assert page.locator("#cfgHeadless").is_checked() is True
            page.locator("#cfgHeadless").evaluate("el => el.click()")
            page.click("#btnSaveScraping")
            page.wait_for_timeout(500)
            assert "Navegador Visível" in page.locator("#navHeadlessBadge").inner_text()
            # Restaura para Headless ON
            page.locator("#cfgHeadless").evaluate("el => el.click()")
            page.click("#btnSaveScraping")
            page.wait_for_timeout(500)
            assert "Headless ON" in page.locator("#navHeadlessBadge").inner_text()

            # 6b. Sub-aba Active Directory & Usuários: busca no AD e promove a Admin em 1 clique
            page.click("button[data-sub='ldap']")
            page.wait_for_selector("#sub-ldap:not(.hidden)")
            assert page.locator("#ldapAdminUsers").is_visible()
            page.fill("#ldapSearchQuery", "cleber.e2e")
            page.click("#btnSearchLdap")
            page.wait_for_selector("#ldapSearchResults >> text=Tornar Admin", timeout=6000)
            page.locator("#ldapSearchResults button:has-text('Tornar Admin')").first.click()
            page.wait_for_selector("#usersBody >> text=cleber.e2e", timeout=6000)

            # 7. Exportação real de arquivo Excel .xlsx com Progress Bar visível
            page.click("button[data-tab='dashboard']")
            page.click("#btnOpenExportModal")
            assert page.locator("#exportProgressBox").count() == 1
            with page.expect_download(timeout=8000) as dl_info:
                page.click("#btnDownloadNewExcel")
            dl = dl_info.value
            assert dl.suggested_filename.endswith(".xlsx")
            page.wait_for_selector("#exportProgressBox:not(.hidden)", timeout=4000)
            assert "100%" in page.locator("#exportProgressPct").inner_text()

            browser.close()
    finally:
        mock_srv.shutdown()
        mock_srv.server_close()

    assert console_errors == [], f"Erros de console encontrados: {console_errors}"
    assert page_errors == [], f"Exceções JS não tratadas: {page_errors}"

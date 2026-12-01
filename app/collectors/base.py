# app/collectors/base.py
"""
Infraestrutura base para conectores oficiais e execução Playwright controlada.
Respeita rigorosamente a configuração 'headless_mode' (habilitada por padrão),
com bloqueio opcional de imagens/fontes/mídia e captura de chamadas XHR/Fetch JSON.
"""
import time
import json
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from typing import Dict, Any, List, Optional

from app.database import get_all_settings
from app.log_manager import get_logger

logger = get_logger("CollectorBase")


def build_http_session(timeout_sec: Optional[int] = None, max_retries: Optional[int] = None) -> requests.Session:
    settings = get_all_settings()
    retries = int(max_retries if max_retries is not None else settings.get("max_retries", 2))
    ua = settings.get(
        "user_agent",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    )
    sess = requests.Session()
    retry_cfg = Retry(
        total=max(0, retries),
        backoff_factor=0.6,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"],
    )
    adapter = HTTPAdapter(max_retries=retry_cfg)
    sess.mount("http://", adapter)
    sess.mount("https://", adapter)
    sess.headers.update({
        "User-Agent": ua,
        "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept": "application/json, text/html, application/xhtml+xml, */*;q=0.8",
    })
    return sess


def fetch_page_with_playwright(
    url: str,
    headless_override: Optional[bool] = None,
    block_heavy_override: Optional[bool] = None,
    capture_xhr: bool = False,
    pre_actions: Optional[List[Dict[str, Any]]] = None,
    wait_ms: int = 1800,
    timeout_sec: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Abre uma URL usando Playwright Chromium respeitando a flag headless_mode.
    Retorna:
      {
        "success": bool,
        "final_url": str,
        "title": str,
        "html": str,
        "xhr_json": [ { "url": str, "status": int, "data": any } ],
        "used_headless": bool,
        "latency_ms": int,
        "error": str,
      }
    """
    settings = get_all_settings()
    headless = bool(settings.get("headless_mode", True) if headless_override is None else headless_override)
    block_heavy = bool(settings.get("block_heavy_assets", True) if block_heavy_override is None else block_heavy_override)
    timeout_ms = int((timeout_sec or settings.get("request_timeout_sec", 30)) * 1000)
    ua = settings.get("user_agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36")

    t0 = time.time()
    xhr_captured: List[Dict[str, Any]] = []

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "success": False,
            "final_url": url,
            "title": "",
            "html": "",
            "xhr_json": [],
            "used_headless": headless,
            "latency_ms": 0,
            "error": "Playwright não está instalado. Execute: pip install playwright && playwright install chromium",
        }

    used_headless = headless
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=headless, args=["--disable-blink-features=AutomationControlled"])
            except Exception as launch_err:
                if not headless:
                    logger.warning(
                        f"Navegador visível não pôde abrir nesta sessão ({launch_err}); aplicando fallback headless=True."
                    )
                    used_headless = True
                    browser = p.chromium.launch(headless=True)
                else:
                    raise

            context = browser.new_context(
                user_agent=ua,
                locale="pt-BR",
                timezone_id="America/Sao_Paulo",
                viewport={"width": 1366, "height": 860},
            )
            page = context.new_page()

            if block_heavy:
                def _route_handler(route):
                    rtype = route.request.resource_type
                    if rtype in ("image", "media", "font"):
                        route.abort()
                    else:
                        route.continue_()
                page.route("**/*", _route_handler)

            if capture_xhr:
                def _on_response(response):
                    try:
                        if response.status >= 400:
                            return
                        ctype = (response.headers.get("content-type") or "").lower()
                        rurl = response.url
                        if "json" in ctype or rurl.endswith(".json"):
                            if len(xhr_captured) >= 25:
                                return
                            body_text = response.text()
                            if body_text and len(body_text) <= 2_500_000:
                                parsed = json.loads(body_text)
                                xhr_captured.append({
                                    "url": rurl,
                                    "status": response.status,
                                    "size": len(body_text),
                                    "data": parsed,
                                })
                    except Exception:
                        pass
                page.on("response", _on_response)

            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 8000))
            except Exception:
                pass

            if wait_ms > 0:
                page.wait_for_timeout(wait_ms)

            # Executa ações pré-configuradas (cliques, scroll, aguardar seletor)
            for act in (pre_actions or []):
                atype = (act.get("type") or "").lower()
                try:
                    if atype == "click" and act.get("selector"):
                        page.locator(act["selector"]).first.click(timeout=4000)
                        page.wait_for_timeout(800)
                    elif atype == "wait_selector" and act.get("selector"):
                        page.wait_for_selector(act["selector"], timeout=5000)
                    elif atype == "scroll":
                        steps = int(act.get("steps", 3))
                        for _ in range(max(1, min(steps, 10))):
                            page.mouse.wheel(0, 1200)
                            page.wait_for_timeout(450)
                    elif atype == "wait":
                        page.wait_for_timeout(int(act.get("ms", 1000)))
                except Exception as act_err:
                    logger.warning(f"Ação Playwright '{atype}' ignorada em {url}: {act_err}")

            html = page.content()
            title = page.title()
            final_url = page.url
            context.close()
            browser.close()

        return {
            "success": True,
            "final_url": final_url,
            "title": title,
            "html": html,
            "xhr_json": xhr_captured,
            "used_headless": used_headless,
            "latency_ms": int((time.time() - t0) * 1000),
            "error": "",
        }
    except Exception as exc:
        logger.error(f"Erro Playwright ao acessar {url}: {exc}")
        return {
            "success": False,
            "final_url": url,
            "title": "",
            "html": "",
            "xhr_json": xhr_captured,
            "used_headless": used_headless,
            "latency_ms": int((time.time() - t0) * 1000),
            "error": str(exc),
        }

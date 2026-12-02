# app/collectors/base.py
"""
Infraestrutura base para conectores oficiais, Playwright controlado e
Monitor Visual do Robô (Live Screen Stream).
- Respeita rigorosamente 'headless_mode' (habilitado por padrão).
- Quando 'headless_mode=False' (Modo Visual) ou 'capture_screenshot=True':
  1. Tenta abrir Chromium visível na sessão local (com assets visuais carregados para legibilidade).
  2. Captura frames JPEG em tempo real da tela do robô para streaming direto no Dashboard Web
     (funciona de qualquer computador da rede interna e contorna limitações de Sessão 0 do Windows!).
"""
import base64
import time
import json
import threading
import requests
from datetime import datetime
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from typing import Dict, Any, List, Optional

from app.database import get_all_settings
from app.log_manager import get_logger

logger = get_logger("CollectorBase")

_LIVE_LOCK = threading.Lock()
_LIVE_BROWSER_FRAME: Dict[str, Any] = {
    "active": False,
    "mode": "idle",  # idle | api | web_scrape
    "provider": "",
    "site_name": "",
    "url": "",
    "title": "",
    "step": "Aguardando execução...",
    "http_status": 0,
    "items_found": 0,
    "samples": [],
    "used_headless": True,
    "timestamp": "",
    "screenshot_b64": "",
    "seq": 0,
}


def reset_live_browser_frame(step: str = "Preparando coletores oficiais...") -> None:
    """Limpa qualquer captura antiga no início de uma nova coleta."""
    with _LIVE_LOCK:
        _LIVE_BROWSER_FRAME.update({
            "active": True,
            "mode": "idle",
            "provider": "",
            "site_name": "",
            "url": "",
            "title": "",
            "step": step,
            "http_status": 0,
            "items_found": 0,
            "samples": [],
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "screenshot_b64": "",
            "seq": _LIVE_BROWSER_FRAME["seq"] + 1,
        })


def update_live_api_frame(
    provider: str,
    site_name: str,
    endpoint: str,
    step: str,
    http_status: int = 200,
    items_found: int = 0,
    samples: Optional[List[str]] = None,
    active: bool = True,
) -> None:
    """Atualiza o Monitor Visual em modo API Oficial (sem mostrar tela de erro 404 ou print antigo)."""
    with _LIVE_LOCK:
        _LIVE_BROWSER_FRAME.update({
            "active": active,
            "mode": "api",
            "provider": provider,
            "site_name": site_name,
            "url": endpoint,
            "title": site_name,
            "step": step,
            "http_status": http_status,
            "items_found": items_found,
            "samples": list(samples or [])[:6],
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "screenshot_b64": "",
            "seq": _LIVE_BROWSER_FRAME["seq"] + 1,
        })


def update_live_browser_frame(
    active: bool,
    url: str = "",
    title: str = "",
    step: str = "",
    used_headless: bool = True,
    screenshot_bytes: Optional[bytes] = None,
) -> None:
    with _LIVE_LOCK:
        _LIVE_BROWSER_FRAME["active"] = active
        _LIVE_BROWSER_FRAME["mode"] = "web_scrape"
        _LIVE_BROWSER_FRAME["provider"] = "Navegador Playwright (Web Scraping)"
        if url:
            _LIVE_BROWSER_FRAME["url"] = url
            _LIVE_BROWSER_FRAME["site_name"] = title or url
        if title:
            _LIVE_BROWSER_FRAME["title"] = title
            _LIVE_BROWSER_FRAME["site_name"] = title
        if step:
            _LIVE_BROWSER_FRAME["step"] = step
        _LIVE_BROWSER_FRAME["used_headless"] = used_headless
        _LIVE_BROWSER_FRAME["timestamp"] = datetime.now().strftime("%H:%M:%S")
        if screenshot_bytes:
            _LIVE_BROWSER_FRAME["screenshot_b64"] = base64.b64encode(screenshot_bytes).decode("ascii")
        _LIVE_BROWSER_FRAME["seq"] += 1


def get_live_browser_frame() -> Dict[str, Any]:
    with _LIVE_LOCK:
        return dict(_LIVE_BROWSER_FRAME)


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
    capture_screenshot: bool = False,
    pre_actions: Optional[List[Dict[str, Any]]] = None,
    wait_ms: int = 1800,
    timeout_sec: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Abre uma URL usando Playwright Chromium respeitando a flag headless_mode.
    Em modo visual (headless=False) ou capture_screenshot=True, captura frames JPEG
    para o Monitor Visual Ao Vivo no Dashboard e preview no Site Learner.
    """
    settings = get_all_settings()
    headless = bool(settings.get("headless_mode", True) if headless_override is None else headless_override)
    visual_requested = (not headless) or capture_screenshot
    # Em modo visual, não bloqueia imagens/fontes para que a tela fique legível para o operador
    if block_heavy_override is not None:
        block_heavy = bool(block_heavy_override)
    else:
        block_heavy = bool(settings.get("block_heavy_assets", True)) and not visual_requested

    timeout_ms = int((timeout_sec or settings.get("request_timeout_sec", 30)) * 1000)
    ua = settings.get("user_agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36")

    t0 = time.time()
    xhr_captured: List[Dict[str, Any]] = []
    final_screenshot_b64 = ""

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "success": False,
            "final_url": url,
            "title": "",
            "html": "",
            "xhr_json": [],
            "screenshot_b64": "",
            "used_headless": headless,
            "latency_ms": 0,
            "error": "Playwright não está instalado. Execute: pip install playwright && playwright install chromium",
        }

    used_headless = headless
    update_live_browser_frame(active=True, url=url, step=f"Abrindo navegador em {url[:65]}...", used_headless=headless)

    try:
        with sync_playwright() as p:
            launch_args = ["--disable-blink-features=AutomationControlled"]
            if not headless:
                launch_args.append("--start-maximized")
            try:
                browser = p.chromium.launch(headless=headless, args=launch_args)
            except Exception as launch_err:
                if not headless:
                    logger.warning(
                        f"Janela gráfica indisponível nesta sessão Windows ({launch_err}); mantendo captura visual ao vivo via headless."
                    )
                    used_headless = True
                    browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
                else:
                    raise

            context = browser.new_context(
                user_agent=ua,
                locale="pt-BR",
                timezone_id="America/Sao_Paulo",
                viewport={"width": 1280, "height": 780},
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
                            if len(xhr_captured) >= 30:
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
            if visual_requested:
                try:
                    shot1 = page.screenshot(type="jpeg", quality=62)
                    update_live_browser_frame(
                        active=True, url=page.url, title=page.title(),
                        step="Página carregada — aguardando dados dinâmicos...",
                        used_headless=used_headless, screenshot_bytes=shot1,
                    )
                except Exception:
                    pass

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

            if visual_requested:
                try:
                    shot_final = page.screenshot(type="jpeg", quality=68)
                    final_screenshot_b64 = base64.b64encode(shot_final).decode("ascii")
                    update_live_browser_frame(
                        active=True, url=final_url, title=title,
                        step=f"Extração concluída ({len(xhr_captured)} APIs XHR capturadas)",
                        used_headless=used_headless, screenshot_bytes=shot_final,
                    )
                except Exception:
                    pass

            context.close()
            browser.close()

        update_live_browser_frame(active=False, url=final_url, title=title, step="Navegador encerrado.", used_headless=used_headless)
        return {
            "success": True,
            "final_url": final_url,
            "title": title,
            "html": html,
            "xhr_json": xhr_captured,
            "screenshot_b64": final_screenshot_b64,
            "used_headless": used_headless,
            "latency_ms": int((time.time() - t0) * 1000),
            "error": "",
        }
    except Exception as exc:
        logger.error(f"Erro Playwright ao acessar {url}: {exc}")
        update_live_browser_frame(active=False, url=url, step=f"Erro: {str(exc)[:100]}", used_headless=used_headless)
        return {
            "success": False,
            "final_url": url,
            "title": "",
            "html": "",
            "xhr_json": xhr_captured,
            "screenshot_b64": final_screenshot_b64,
            "used_headless": used_headless,
            "latency_ms": int((time.time() - t0) * 1000),
            "error": str(exc),
        }

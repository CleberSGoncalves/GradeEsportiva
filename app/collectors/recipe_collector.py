# app/collectors/recipe_collector.py
"""
Conector 4 (Dinâmico): Executor de Receitas Aprendidas (SiteRecipe).
Executa fontes oficiais adicionadas pelo usuário através do Site Learner Studio,
suportando 4 estratégias resilientes:
  - json_api      : consumo direto de API JSON oficial (inclusive XHR descoberta)
  - json_ld       : extração estruturada Schema.org (SportsEvent / Event)
  - html_selectors: parsing HTTP + BeautifulSoup via seletores CSS
  - playwright_dom: renderização dinâmica com Playwright (headless configurável) + seletores CSS
"""
import re
import json
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple

from bs4 import BeautifulSoup

from app.database import get_all_settings
from app.collectors.base import build_http_session, fetch_page_with_playwright
from app.normalizer import normalize_event_record, normalize_slug
from app.log_manager import get_logger

logger = get_logger("RecipeCollector")


def _get_nested_value(obj: Any, path: str) -> Any:
    """Resolve caminhos dot-notation em dicts/lists (ex: 'equipes.mandante.nome' ou 'competitors.0.name')."""
    if obj is None or not path:
        return None
    if path == ".":
        return obj
    cur = obj
    for part in path.split("."):
        if cur is None:
            return None
        if isinstance(cur, list):
            try:
                idx = int(part)
                cur = cur[idx] if 0 <= idx < len(cur) else None
            except ValueError:
                # Extrai subcampo de lista de dicts juntando por vírgula
                vals = [_get_nested_value(el, part) for el in cur]
                vals = [v for v in vals if v not in (None, "")]
                return ", ".join(str(v) for v in vals) if vals else None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def _extract_field_from_json(item: Dict[str, Any], spec: Any) -> str:
    if not spec:
        return ""
    if isinstance(spec, list):
        for candidate in spec:
            val = _extract_field_from_json(item, candidate)
            if val:
                return val
        return ""
    if isinstance(spec, dict):
        if "const" in spec:
            return str(spec["const"])
        path = spec.get("path", "")
        val = _get_nested_value(item, path)
        txt = _stringify(val)
        if spec.get("regex") and txt:
            m = re.search(spec["regex"], txt, re.IGNORECASE)
            if m:
                return (m.group(1) if m.groups() else m.group(0)).strip()
        return txt
    if isinstance(spec, str):
        if spec.startswith("const:"):
            return spec[6:].strip()
        return _stringify(_get_nested_value(item, spec))
    return ""


def _stringify(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        parts = [_stringify(x) for x in val]
        return ", ".join(p for p in parts if p)
    if isinstance(val, dict):
        for k in ("name", "nome", "displayName", "shortName", "title", "label", "value"):
            if val.get(k):
                return str(val[k]).strip()
        return ""
    return str(val).strip()


def _extract_field_from_html_node(node: Any, spec: Any) -> str:
    if not spec:
        return ""
    if isinstance(spec, list):
        for cand in spec:
            v = _extract_field_from_html_node(node, cand)
            if v:
                return v
        return ""
    if isinstance(spec, dict):
        if "const" in spec:
            return str(spec["const"])
        sel = spec.get("selector", "")
        attr = spec.get("attr", "")
        regex = spec.get("regex", "")
        txt = _select_text_or_attr(node, sel, attr)
        if regex and txt:
            m = re.search(regex, txt, re.IGNORECASE)
            if m:
                return (m.group(1) if m.groups() else m.group(0)).strip()
        return txt
    if isinstance(spec, str):
        if spec.startswith("const:"):
            return spec[6:].strip()
        if "@" in spec and not spec.startswith("@"):
            sel, attr = spec.rsplit("@", 1)
            return _select_text_or_attr(node, sel.strip(), attr.strip())
        return _select_text_or_attr(node, spec, "")
    return ""


def _select_text_or_attr(node: Any, selector: str, attr: str = "") -> str:
    if not selector or selector == "self":
        target = node
    else:
        try:
            target = node.select_one(selector)
        except Exception:
            target = None
    if target is None:
        return ""
    if attr:
        val = target.get(attr)
        if isinstance(val, list):
            return " ".join(str(x) for x in val).strip()
        return str(val or "").strip()
    return " ".join(target.get_text(" ", strip=True).split())


def _resolve_date_placeholders(url: str, target_date_iso: Optional[str]) -> str:
    if not target_date_iso:
        return url
    try:
        dt = datetime.strptime(target_date_iso, "%Y-%m-%d")
        return (
            url.replace("{YYYY-MM-DD}", target_date_iso)
               .replace("{YYYYMMDD}", dt.strftime("%Y%m%d"))
               .replace("{DD/MM/YYYY}", dt.strftime("%d/%m/%Y"))
               .replace("{YYYY}", dt.strftime("%Y"))
               .replace("{MM}", dt.strftime("%m"))
               .replace("{DD}", dt.strftime("%d"))
        )
    except Exception:
        return url


def _extract_json_ld_items(html: str, default_broadcaster: str, default_prefix: str, source_url: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html or "", "html.parser")
    raw_items: List[Dict[str, Any]] = []

    def _consume(obj: Any):
        if isinstance(obj, list):
            for el in obj:
                _consume(el)
        elif isinstance(obj, dict):
            if "@graph" in obj:
                _consume(obj["@graph"])
            otype = str(obj.get("@type", ""))
            if any(t in otype for t in ("SportsEvent", "BroadcastEvent", "Event")):
                home = _stringify(obj.get("homeTeam"))
                away = _stringify(obj.get("awayTeam"))
                comps = obj.get("competitor")
                if not home and isinstance(comps, list) and len(comps) >= 1:
                    home = _stringify(comps[0])
                    if len(comps) >= 2:
                        away = _stringify(comps[1])
                broadcaster = (
                    _stringify(obj.get("publishedOn"))
                    or _stringify(obj.get("broadcastOfEvent"))
                    or _stringify(obj.get("organizer"))
                    or default_broadcaster
                )
                comp_name = _stringify(obj.get("superEvent")) or _stringify(obj.get("sport"))
                raw_items.append({
                    "DATA": str(obj.get("startDate") or ""),
                    "HORA": "",
                    "EMISSORA": broadcaster,
                    "TIME CASA": home,
                    "TIME VISITANTE": away,
                    "CAMPEONATO": comp_name,
                    "raw_title": str(obj.get("name") or ""),
                    "source_url": str(obj.get("url") or source_url),
                })

    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            _consume(json.loads(sc.string or "{}"))
        except Exception:
            continue
    return raw_items


def execute_recipe(
    recipe: Dict[str, Any],
    source_url: str,
    target_date_iso: Optional[str] = None,
    default_broadcaster: str = "",
    default_prefix: str = "",
    source_slug: str = "",
    source_name: str = "",
    filter_by_date: bool = True,
    prefetched_html: Optional[str] = None,
    prefetched_json: Any = None,
    headless_override: Optional[bool] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Executa uma SiteRecipe e retorna (eventos_normalizados, avisos).
    """
    strategy = (recipe.get("strategy") or "html_selectors").lower()
    endpoint = _resolve_date_placeholders(recipe.get("endpoint") or source_url, target_date_iso)
    fmap = recipe.get("field_mapping") or {}
    eff_broadcaster = recipe.get("default_broadcaster") or default_broadcaster or ""
    eff_prefix = recipe.get("default_prefix") or default_prefix or ""
    filter_kws = [normalize_slug(k) for k in (recipe.get("filter_keywords") or []) if str(k).strip()]
    exclude_kws = [normalize_slug(k) for k in (recipe.get("exclude_keywords") or []) if str(k).strip()]

    settings = get_all_settings()
    timeout = int(settings.get("request_timeout_sec", 30))
    warnings: List[str] = []
    raw_items: List[Dict[str, Any]] = []

    try:
        if strategy == "json_api":
            data = prefetched_json
            if data is None:
                sess = build_http_session(timeout_sec=timeout)
                extra_headers = recipe.get("headers") or {}
                if extra_headers:
                    sess.headers.update(extra_headers)
                resp = sess.get(endpoint, timeout=timeout)
                resp.raise_for_status()
                data = resp.json()

            item_path = recipe.get("item_path", "")
            items = _get_nested_value(data, item_path) if item_path else data
            if isinstance(items, dict):
                items = [items]
            if not isinstance(items, list):
                items = []

            for it in items:
                if not isinstance(it, dict):
                    continue
                rec = {
                    "DATA": _extract_field_from_json(it, fmap.get("DATA")),
                    "EMISSORA": _extract_field_from_json(it, fmap.get("EMISSORA")) or eff_broadcaster,
                    "HORA": _extract_field_from_json(it, fmap.get("HORA")),
                    "TIME CASA": _extract_field_from_json(it, fmap.get("TIME CASA")),
                    "TIME VISITANTE": _extract_field_from_json(it, fmap.get("TIME VISITANTE")),
                    "CAMPEONATO": _extract_field_from_json(it, fmap.get("CAMPEONATO")),
                    "raw_title": _extract_field_from_json(it, fmap.get("TITLE")) or _extract_field_from_json(it, fmap.get("raw_title")),
                    "source_url": _extract_field_from_json(it, fmap.get("URL")) or endpoint,
                }
                raw_items.append(rec)

        elif strategy == "json_ld":
            html = prefetched_html
            if html is None:
                if recipe.get("use_playwright"):
                    res = fetch_page_with_playwright(endpoint, headless_override=headless_override, pre_actions=recipe.get("pre_actions"))
                    if not res["success"]:
                        return [], [res["error"]]
                    html = res["html"]
                else:
                    sess = build_http_session(timeout_sec=timeout)
                    resp = sess.get(endpoint, timeout=timeout)
                    resp.raise_for_status()
                    html = resp.text
            raw_items = _extract_json_ld_items(html, eff_broadcaster, eff_prefix, endpoint)

        else:  # html_selectors ou playwright_dom
            html = prefetched_html
            if html is None:
                use_pw = strategy == "playwright_dom" or bool(recipe.get("use_playwright")) or bool(recipe.get("pre_actions"))
                if use_pw:
                    res = fetch_page_with_playwright(
                        endpoint,
                        headless_override=headless_override,
                        pre_actions=recipe.get("pre_actions"),
                        wait_ms=int(recipe.get("wait_ms", 1800)),
                    )
                    if not res["success"]:
                        return [], [res["error"]]
                    html = res["html"]
                else:
                    sess = build_http_session(timeout_sec=timeout)
                    resp = sess.get(endpoint, timeout=timeout)
                    resp.raise_for_status()
                    html = resp.text

            soup = BeautifulSoup(html or "", "html.parser")
            row_selector = recipe.get("row_selector") or "table tbody tr"
            nodes = soup.select(row_selector)
            for node in nodes:
                rec = {
                    "DATA": _extract_field_from_html_node(node, fmap.get("DATA")),
                    "EMISSORA": _extract_field_from_html_node(node, fmap.get("EMISSORA")) or eff_broadcaster,
                    "HORA": _extract_field_from_html_node(node, fmap.get("HORA")),
                    "TIME CASA": _extract_field_from_html_node(node, fmap.get("TIME CASA")),
                    "TIME VISITANTE": _extract_field_from_html_node(node, fmap.get("TIME VISITANTE")),
                    "CAMPEONATO": _extract_field_from_html_node(node, fmap.get("CAMPEONATO")),
                    "raw_title": _extract_field_from_html_node(node, fmap.get("TITLE")) or " ".join(node.get_text(" ", strip=True).split())[:200],
                    "source_url": _extract_field_from_html_node(node, fmap.get("URL")) or endpoint,
                }
                raw_items.append(rec)

    except Exception as exc:
        logger.error(f"Falha ao executar receita ({strategy}) em {endpoint}: {exc}")
        return [], [str(exc)]

    fallback_dt = None
    if target_date_iso:
        try:
            fallback_dt = datetime.strptime(target_date_iso, "%Y-%m-%d")
        except Exception:
            pass

    normalized: List[Dict[str, Any]] = []
    for r in raw_items:
        norm = normalize_event_record(
            r,
            default_broadcaster=eff_broadcaster,
            default_prefix=eff_prefix,
            fallback_date=fallback_dt,
            source_slug=source_slug,
            source_name=source_name,
        )
        if not norm:
            continue

        # Filtro opcional por palavras-chave da instrução do usuário
        hay = normalize_slug(f"{norm['home_team']} {norm['away_team']} {norm['championship']} {norm['broadcaster']} {norm['raw_title']}")
        if filter_kws and not any(k in hay for k in filter_kws):
            continue
        if exclude_kws and any(k in hay for k in exclude_kws):
            continue

        # Filtra pela data-alvo se solicitado e se o registro possuía data explícita
        if filter_by_date and target_date_iso and norm["event_date_iso"] != target_date_iso:
            continue

        normalized.append(norm)

    return normalized, warnings

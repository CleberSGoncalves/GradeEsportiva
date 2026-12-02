# app/site_learner.py
"""
Site Learner Studio — Motor Inteligente de Aprendizado de Novos Sites Oficiais.
Quando o usuário fornece uma URL oficial e descreve o que deseja coletar, o motor:
  Camada 1: Inspeciona via HTTP direto e Playwright (interceptando chamadas XHR/Fetch JSON)
  Camada 2: Detecta APIs JSON oficiais, JSON-LD (SportsEvent) e __NEXT_DATA__
  Camada 3: Analisa tabelas HTML e cards repetitivos com heurística esportiva local (100% gratuita)
  Camada 4: Se Gemini API estiver configurado, sintetiza/refina a receita com base na instrução em linguagem natural
  Dry-Run : Executa a receita imediatamente e retorna a prévia já mapeada nas 6 colunas canônicas!
"""
import re
import json
from collections import Counter
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from app.collectors.base import build_http_session, fetch_page_with_playwright
from app.collectors.recipe_collector import execute_recipe
from app.gemini_client import call_gemini_json, is_gemini_available
from app.normalizer import normalize_slug
from app.log_manager import get_logger

logger = get_logger("SiteLearner")

DATE_PAT = re.compile(r"\b(\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?|\d{4}-\d{2}-\d{2})\b")
TIME_PAT = re.compile(r"\b([01]?\d|2[0-3])\s*[:hH]\s*([0-5]\d)\b")
MATCH_PAT = re.compile(r".+\s+(?:x|X|vs\.?|VS\.?)\s+.+")

KNOWN_BROADCASTERS = [
    "sportv", "premiere", "globo", "cazétv", "cazetv", "espn", "disney+", "disney",
    "star+", "canal goat", "goat", "lnf tv", "youtube", "band", "bandsports",
    "tnt", "max", "prime video", "paramount+", "record", "sbt", "cazé", "nsports", "dazn",
]

# Biblioteca de Templates Oficiais (1-Clique no Site Learner Studio)
OFFICIAL_SITE_TEMPLATES: List[Dict[str, Any]] = [
    {
        "id": "cbv_superliga",
        "name": "CBV — Superliga de Vôlei",
        "url": "https://superliga.cbv.com.br/tabela",
        "default_broadcaster": "SporTV 2",
        "default_prefix": "VOL",
        "instruction": "Coletar tabela oficial de jogos da Superliga Masculina e Feminina com data, horário, equipes e emissora de transmissão.",
    },
    {
        "id": "lnb_nbb",
        "name": "LNB — Novo Basquete Brasil (NBB)",
        "url": "https://lnb.com.br/nbb/tabela-de-jogos/",
        "default_broadcaster": "YouTube NBB",
        "default_prefix": "BAS",
        "instruction": "Coletar tabela de partidas do NBB com data, horário, time mandante, visitante e canal de transmissão.",
    },
    {
        "id": "lnf_futsal",
        "name": "LNF — Liga Nacional de Futsal",
        "url": "https://ligafutsal.com.br/competicoes/tabela/",
        "default_broadcaster": "LNF TV",
        "default_prefix": "FSA",
        "instruction": "Coletar partidas da Liga Nacional de Futsal com data, hora, equipes e transmissão.",
    },
    {
        "id": "stock_car",
        "name": "Stock Car Pro Series (Calendário)",
        "url": "https://www.stockproseries.com.br/calendario",
        "default_broadcaster": "BandSports",
        "default_prefix": "AUT",
        "instruction": "Coletar etapas e corridas da Stock Car com data, horário, circuito/etapa e transmissão.",
    },
    {
        "id": "wsl_surf",
        "name": "WSL — World Surf League",
        "url": "https://www.worldsurfleague.com/events",
        "default_broadcaster": "SporTV",
        "default_prefix": "SRF",
        "instruction": "Coletar eventos e etapas do circuito mundial de surfe WSL CT / Challenger com datas e local.",
    },
    {
        "id": "fpf_paulista",
        "name": "FPF — Futebol Paulista",
        "url": "https://futebolpaulista.com.br/Competicoes/",
        "default_broadcaster": "TNT",
        "default_prefix": "FUT",
        "instruction": "Coletar jogos do Campeonato Paulista com data, hora, mandante, visitante e emissora.",
    },
]

JSON_FIELD_HINTS = {
    "DATA": ["data", "date", "startdate", "start_date", "data_jogo", "data_realizacao", "day", "datetime", "scheduled_at", "timestamp", "dia"],
    "HORA": ["hora", "time", "horario", "hora_jogo", "hora_realizacao", "start_time", "starttime", "kickoff"],
    "EMISSORA": ["emissora", "transmissao", "canal", "canais", "broadcaster", "broadcast", "channel", "network", "tv", "streaming", "onde_assistir", "plataforma"],
    "TIME CASA": ["time_casa", "mandante", "home", "hometeam", "home_team", "equipe_casa", "equipe_mandante", "equipe1", "atleta1", "piloto", "team1", "local"],
    "TIME VISITANTE": ["time_visitante", "visitante", "away", "awayteam", "away_team", "equipe_visitante", "equipe2", "atleta2", "team2", "visitor"],
    "CAMPEONATO": ["campeonato", "competicao", "torneio", "liga", "championship", "competition", "league", "tournament", "evento", "etapa", "categoria"],
    "TITLE": ["titulo", "title", "nome", "name", "jogo", "partida", "confronto", "match", "event", "descricao", "description"],
    "URL": ["url", "link", "href", "permalink"],
}


def _find_best_json_array(data: Any, prefix_path: str = "") -> List[Tuple[str, List[Dict[str, Any]], int]]:
    """Procura recursivamente arrays de objetos com cara de eventos esportivos dentro de um JSON."""
    candidates: List[Tuple[str, List[Dict[str, Any]], int]] = []

    def _score_dict_list(arr: List[Any]) -> int:
        dict_items = [x for x in arr if isinstance(x, dict)]
        if not dict_items:
            return 0
        sample = dict_items[:5]
        keys_flat = set()
        text_blob = ""
        for s in sample:
            for k, v in s.items():
                keys_flat.add(normalize_slug(k))
                if isinstance(v, (str, int, float)):
                    text_blob += " " + str(v)
                elif isinstance(v, dict):
                    for k2, v2 in v.items():
                        keys_flat.add(normalize_slug(f"{k}_{k2}"))
                        keys_flat.add(normalize_slug(k2))
                        if isinstance(v2, (str, int, float)):
                            text_blob += " " + str(v2)

        score = 0
        for field, hints in JSON_FIELD_HINTS.items():
            for h in hints:
                hn = normalize_slug(h)
                if any(hn == kf or hn in kf for kf in keys_flat):
                    score += 8 if field in ("TIME CASA", "TIME VISITANTE", "DATA", "EMISSORA") else 5
                    break

        if DATE_PAT.search(text_blob):
            score += 6
        if TIME_PAT.search(text_blob):
            score += 6
        if MATCH_PAT.search(text_blob):
            score += 6
        if any(b in text_blob.lower() for b in KNOWN_BROADCASTERS):
            score += 6
        return score

    def _walk(node: Any, path: str):
        if isinstance(node, list):
            dict_items = [x for x in node if isinstance(x, dict)]
            if dict_items:
                sc = _score_dict_list(dict_items)
                if sc >= 10:
                    candidates.append((path, dict_items, sc))
            for idx, el in enumerate(node[:3]):
                if isinstance(el, (dict, list)):
                    _walk(el, f"{path}.{idx}" if path else str(idx))
        elif isinstance(node, dict):
            for k, v in node.items():
                if isinstance(v, (dict, list)):
                    npath = f"{path}.{k}" if path else k
                    _walk(v, npath)

    _walk(data, prefix_path)
    candidates.sort(key=lambda x: (x[2], len(x[1])), reverse=True)
    return candidates


def _flatten_keys(sample: Dict[str, Any], prefix: str = "", depth: int = 0) -> List[Tuple[str, str]]:
    """Retorna pares (dot_path, sample_value_str) até profundidade 3."""
    out: List[Tuple[str, str]] = []
    if depth > 3 or not isinstance(sample, dict):
        return out
    for k, v in sample.items():
        path = f"{prefix}.{k}" if prefix else k
        if isinstance(v, (str, int, float)) and str(v).strip():
            out.append((path, str(v).strip()))
        elif isinstance(v, dict):
            out.extend(_flatten_keys(v, path, depth + 1))
        elif isinstance(v, list) and v:
            if isinstance(v[0], (str, int, float)):
                out.append((path, ", ".join(str(x) for x in v[:4])))
            elif isinstance(v[0], dict):
                # Preferência por subcampo nome/name em listas de dicts
                for subk in ("nome", "name", "displayName", "shortName"):
                    if subk in v[0]:
                        out.append((f"{path}.{subk}", str(v[0][subk])))
                        break
    return out


def _infer_json_recipe(
    endpoint: str,
    item_path: str,
    sample_items: List[Dict[str, Any]],
    default_broadcaster: str,
    default_prefix: str,
) -> Dict[str, Any]:
    # Agrega caminhos de até 3 itens para lidar com campos opcionais
    path_samples: Dict[str, List[str]] = {}
    for s in sample_items[:4]:
        for p, v in _flatten_keys(s):
            path_samples.setdefault(p, []).append(v)

    field_mapping: Dict[str, str] = {}
    used_paths = set()

    for canonical, hints in JSON_FIELD_HINTS.items():
        best_p = ""
        best_score = 0
        for p, vals in path_samples.items():
            if p in used_paths and canonical not in ("DATA", "HORA"):
                continue
            p_norm = normalize_slug(p.replace(".", " "))
            last_seg = normalize_slug(p.split(".")[-1])
            score = 0
            for h in hints:
                hn = normalize_slug(h)
                if last_seg == hn:
                    score += 15
                elif hn in p_norm:
                    score += 8

            joined = " ".join(vals)
            if canonical == "DATA" and DATE_PAT.search(joined):
                score += 10
            elif canonical == "HORA" and TIME_PAT.search(joined):
                score += 10
            elif canonical == "EMISSORA" and any(b in joined.lower() for b in KNOWN_BROADCASTERS):
                score += 12
            elif canonical == "TITLE" and MATCH_PAT.search(joined):
                score += 10

            if score > best_score:
                best_score = score
                best_p = p

        if best_p and best_score >= 8:
            field_mapping[canonical] = best_p
            used_paths.add(best_p)

    # Se DATA contém ISO com 'T' e HORA não foi achado separadamente, reutiliza DATA para HORA
    if "DATA" in field_mapping and "HORA" not in field_mapping:
        if any("T" in v for v in path_samples.get(field_mapping["DATA"], [])):
            field_mapping["HORA"] = field_mapping["DATA"]

    return {
        "strategy": "json_api",
        "endpoint": endpoint,
        "item_path": item_path,
        "field_mapping": field_mapping,
        "default_broadcaster": default_broadcaster,
        "default_prefix": default_prefix,
        "use_playwright": False,
    }


def _infer_html_table_recipe(
    html: str,
    url: str,
    default_broadcaster: str,
    default_prefix: str,
    use_playwright: bool = False,
) -> Optional[Dict[str, Any]]:
    soup = BeautifulSoup(html or "", "html.parser")
    best_recipe = None
    best_score = 0

    for idx, table in enumerate(soup.find_all("table")):
        rows = table.select("tbody tr") or table.find_all("tr")
        if len(rows) < 1:
            continue

        headers = [normalize_slug(th.get_text(" ", strip=True)) for th in table.select("thead th, tr th")]
        data_rows = [r for r in rows if r.find_all("td")]
        if not data_rows:
            continue

        num_cols = max(len(r.find_all("td")) for r in data_rows[:5])
        if num_cols < 2:
            continue

        col_values: Dict[int, List[str]] = {c: [] for c in range(num_cols)}
        for r in data_rows[:8]:
            tds = r.find_all("td")
            for c_i, td in enumerate(tds):
                col_values[c_i].append(" ".join(td.get_text(" ", strip=True).split()))

        fmap: Dict[str, str] = {}
        assigned_cols = set()
        score = 0

        header_rules = {
            "DATA": ["data", "dia", "date"],
            "HORA": ["hora", "horario", "time", "inicio"],
            "EMISSORA": ["emissora", "canal", "transmissao", "onde assistir", "tv", "streaming"],
            "TIME CASA": ["casa", "mandante", "time casa", "equipe 1", "atleta", "piloto", "home"],
            "TIME VISITANTE": ["visitante", "time visitante", "equipe 2", "away"],
            "CAMPEONATO": ["campeonato", "competicao", "torneio", "liga", "etapa", "modalidade"],
            "TITLE": ["jogo", "partida", "confronto", "evento", "duelo", "match"],
        }

        # 1. Matching por cabeçalho da tabela
        for canonical, kws in header_rules.items():
            for c_i, htxt in enumerate(headers):
                if c_i in assigned_cols or c_i >= num_cols:
                    continue
                if any(k in htxt for k in kws):
                    fmap[canonical] = f"td:nth-child({c_i + 1})"
                    assigned_cols.add(c_i)
                    score += 12
                    break

        # 2. Matching por conteúdo das células (para colunas não identificadas pelo header)
        for c_i in range(num_cols):
            if c_i in assigned_cols:
                continue
            vals = col_values.get(c_i, [])
            joined = " ".join(vals)
            if "DATA" not in fmap and any(DATE_PAT.search(v) for v in vals):
                fmap["DATA"] = f"td:nth-child({c_i + 1})"
                assigned_cols.add(c_i)
                score += 10
            elif "HORA" not in fmap and any(TIME_PAT.search(v) for v in vals):
                fmap["HORA"] = f"td:nth-child({c_i + 1})"
                assigned_cols.add(c_i)
                score += 10
            elif "EMISSORA" not in fmap and any(b in joined.lower() for b in KNOWN_BROADCASTERS):
                fmap["EMISSORA"] = f"td:nth-child({c_i + 1})"
                assigned_cols.add(c_i)
                score += 10
            elif "TITLE" not in fmap and "TIME CASA" not in fmap and any(MATCH_PAT.search(v) for v in vals):
                fmap["TITLE"] = f"td:nth-child({c_i + 1})"
                assigned_cols.add(c_i)
                score += 10

        if score > best_score and (fmap.get("TIME CASA") or fmap.get("TITLE")):
            best_score = score
            table_id = table.get("id")
            table_cls = [c for c in (table.get("class") or []) if re.match(r"^[A-Za-z0-9_-]+$", c)]
            if table_id:
                t_sel = f"table#{table_id}"
            elif table_cls:
                t_sel = "table." + ".".join(table_cls[:2])
            else:
                t_sel = f"table:nth-of-type({idx + 1})"
            has_tbody = bool(table.find("tbody"))
            row_sel = f"{t_sel} tbody tr" if has_tbody else f"{t_sel} tr"
            best_recipe = {
                "strategy": "playwright_dom" if use_playwright else "html_selectors",
                "endpoint": url,
                "row_selector": row_sel,
                "field_mapping": fmap,
                "default_broadcaster": default_broadcaster,
                "default_prefix": default_prefix,
                "use_playwright": use_playwright,
            }

    return best_recipe


def _infer_html_cards_recipe(
    html: str,
    url: str,
    default_broadcaster: str,
    default_prefix: str,
    use_playwright: bool = False,
) -> Optional[Dict[str, Any]]:
    """Detecta blocos/cards repetitivos (div, li, article) que contêm jogos esportivos."""
    soup = BeautifulSoup(html or "", "html.parser")
    groups: Dict[str, List[Any]] = {}

    for el in soup.find_all(["article", "li", "div"]):
        classes = [c for c in (el.get("class") or []) if re.match(r"^[A-Za-z0-9_-]+$", c)]
        if not classes:
            continue
        txt = " ".join(el.get_text(" ", strip=True).split())
        if len(txt) < 12 or len(txt) > 320:
            continue
        # Verifica se o card parece um evento esportivo
        signals = 0
        if DATE_PAT.search(txt):
            signals += 1
        if TIME_PAT.search(txt):
            signals += 1
        if MATCH_PAT.search(txt):
            signals += 2
        if any(b in txt.lower() for b in KNOWN_BROADCASTERS):
            signals += 1
        if signals >= 2:
            sig = f"{el.name}." + ".".join(classes[:2])
            groups.setdefault(sig, []).append(el)

    if not groups:
        return None

    # Escolhe grupo com mais itens (e seletores mais específicos)
    best_sig, best_nodes = max(groups.items(), key=lambda kv: (len(kv[1]), len(kv[0])))
    sample = best_nodes[0]
    fmap: Dict[str, Any] = {}

    # Tenta achar filhos específicos dentro do card
    for child in sample.find_all(["span", "div", "p", "a", "h2", "h3", "h4", "time", "strong", "small"]):
        c_classes = [c for c in (child.get("class") or []) if re.match(r"^[A-Za-z0-9_-]+$", c)]
        ctext = " ".join(child.get_text(" ", strip=True).split())
        if not ctext or not c_classes:
            continue
        csel = f"{child.name}.{c_classes[0]}"
        cname = " ".join(c_classes).lower()

        if "DATA" not in fmap and (DATE_PAT.search(ctext) or any(k in cname for k in ("date", "data", "day"))):
            fmap["DATA"] = csel
        elif "HORA" not in fmap and (TIME_PAT.search(ctext) or any(k in cname for k in ("time", "hora", "hour"))):
            fmap["HORA"] = csel
        elif "EMISSORA" not in fmap and (any(b in ctext.lower() for b in KNOWN_BROADCASTERS) or any(k in cname for k in ("channel", "broadcaster", "emissora", "tv", "canal"))):
            fmap["EMISSORA"] = csel
        elif "TIME CASA" not in fmap and any(k in cname for k in ("home", "mandante", "casa")):
            fmap["TIME CASA"] = csel
        elif "TIME VISITANTE" not in fmap and any(k in cname for k in ("away", "visitante")):
            fmap["TIME VISITANTE"] = csel
        elif "CAMPEONATO" not in fmap and any(k in cname for k in ("league", "comp", "camp", "tourn", "championship")):
            fmap["CAMPEONATO"] = csel
        elif "TITLE" not in fmap and MATCH_PAT.search(ctext):
            fmap["TITLE"] = csel

    # Fallbacks regex sobre o próprio texto do card
    if "DATA" not in fmap:
        fmap["DATA"] = {"selector": "self", "regex": r"(\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?|\d{4}-\d{2}-\d{2})"}
    if "HORA" not in fmap:
        fmap["HORA"] = {"selector": "self", "regex": r"([01]?\d:[0-5]\d)"}
    if "TITLE" not in fmap and "TIME CASA" not in fmap:
        fmap["TITLE"] = "self"

    return {
        "strategy": "playwright_dom" if use_playwright else "html_selectors",
        "endpoint": url,
        "row_selector": best_sig,
        "field_mapping": fmap,
        "default_broadcaster": default_broadcaster,
        "default_prefix": default_prefix,
        "use_playwright": use_playwright,
    }


def _synthesize_recipe_with_gemini(
    url: str,
    user_instruction: str,
    default_broadcaster: str,
    default_prefix: str,
    html_snippet: str,
    xhr_summaries: List[Dict[str, Any]],
    feedback: str,
    previous_recipe: Optional[Dict[str, Any]],
    operator: str,
) -> Optional[Dict[str, Any]]:
    if not is_gemini_available():
        return None

    prompt = f"""
Você é um arquiteto de scraping esportivo da IBOPE Repucom.
Analise os dados capturados da URL oficial e crie a MELHOR receita JSON (`SiteRecipe`) para extrair eventos esportivos nas 6 colunas canônicas:
DATA (DD/MM/AAAA), EMISSORA, HORA (HH:MM), TIME CASA, TIME VISITANTE, CAMPEONATO.

URL: {url}
Instrução do usuário: {user_instruction or "Coletar todos os eventos esportivos exibidos com data, hora, equipes/atleta, emissora e campeonato."}
Emissora padrão (se ausente na página): {default_broadcaster or "Nenhuma"}
Prefixo padrão (ex: FUT, VOL, BAS, AUT): {default_prefix or "Detectar automaticamente"}
Feedback de refinamento do usuário: {feedback or "Nenhum"}
Receita anterior (se refinamento): {json.dumps(previous_recipe, ensure_ascii=False) if previous_recipe else "Nenhuma"}

APIs JSON (XHR/Fetch) interceptadas na página:
{json.dumps(xhr_summaries[:5], ensure_ascii=False)[:4500]}

Trecho limpo do HTML da página:
{html_snippet[:6000]}

Responda APENAS um objeto JSON válido com o esquema exato:
{{
  "strategy": "json_api" | "json_ld" | "html_selectors" | "playwright_dom",
  "endpoint": "URL da API JSON (se json_api) ou URL da página",
  "item_path": "caminho dot-notation até o array de eventos (somente para json_api, ex: data.jogos ou vazio se raiz for array)",
  "row_selector": "seletor CSS de cada linha/card (somente para html_selectors/playwright_dom)",
  "use_playwright": true | false,
  "field_mapping": {{
    "DATA": "caminho/seletor ou objeto {{selector/path, regex}}",
    "EMISSORA": "...",
    "HORA": "...",
    "TIME CASA": "...",
    "TIME VISITANTE": "...",
    "CAMPEONATO": "...",
    "TITLE": "..."
  }},
  "filter_keywords": [],
  "exclude_keywords": [],
  "default_broadcaster": "{default_broadcaster}",
  "default_prefix": "{default_prefix}",
  "explanation": "Resumo curto em português explicando a estratégia escolhida"
}}
"""
    return call_gemini_json(prompt, module="SiteLearner", target=url[:120], operator=operator)


def _compact_html_for_ai(html: str) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "svg", "noscript", "iframe", "header", "footer", "nav"]):
        if tag.name == "script" and tag.get("type") == "application/ld+json":
            continue
        tag.decompose()
    body = soup.body or soup
    text = re.sub(r"\s+", " ", str(body))
    return text[:6500]


def learn_site(
    url: str,
    user_instruction: str = "",
    default_broadcaster: str = "",
    default_prefix: str = "",
    force_visible: bool = False,
    feedback: str = "",
    previous_recipe: Optional[Dict[str, Any]] = None,
    operator: str = "system",
) -> Dict[str, Any]:
    """
    Executa o ciclo completo de descoberta, inferência de receita e validação dry-run.
    """
    clean_url = (url or "").strip()
    if not clean_url or not urlparse(clean_url).scheme in ("http", "https"):
        return {"success": False, "error": "Informe uma URL válida começando com http:// ou https://"}

    logger.info(f"Site Learner iniciado para '{clean_url}' (operador={operator}, visual={force_visible})")

    sess = build_http_session(timeout_sec=20)
    http_html = ""
    direct_json = None
    xhr_captured: List[Dict[str, Any]] = []
    screenshot_b64 = ""
    used_playwright = False
    used_headless = True
    page_title = ""

    # 1. Tentativa HTTP direta (instantânea para APIs JSON diretas e páginas HTML estáticas)
    try:
        resp = sess.get(clean_url, timeout=18)
        ctype = (resp.headers.get("content-type") or "").lower()
        if resp.status_code == 200:
            if "json" in ctype or clean_url.lower().endswith(".json"):
                direct_json = resp.json()
            else:
                http_html = resp.text
                m_title = re.search(r"<title[^>]*>(.*?)</title>", http_html, re.IGNORECASE | re.DOTALL)
                page_title = m_title.group(1).strip() if m_title else ""
    except Exception as exc:
        logger.warning(f"Site Learner HTTP inicial falhou em {clean_url}: {exc}")

    # 2. Avaliação inicial local (antes de precisar abrir Playwright)
    candidate_recipes: List[Tuple[str, Dict[str, Any], Any, Optional[str]]] = []

    if direct_json is not None:
        arr_cands = _find_best_json_array(direct_json)
        if arr_cands:
            best_path, best_items, _ = arr_cands[0]
            rec = _infer_json_recipe(clean_url, best_path, best_items, default_broadcaster, default_prefix)
            candidate_recipes.append(("API JSON Direta", rec, direct_json, None))

    if http_html:
        # JSON-LD estático
        if "application/ld+json" in http_html:
            rec_ld = {
                "strategy": "json_ld",
                "endpoint": clean_url,
                "field_mapping": {},
                "default_broadcaster": default_broadcaster,
                "default_prefix": default_prefix,
                "use_playwright": False,
            }
            candidate_recipes.append(("Dados Estruturados JSON-LD (Schema.org)", rec_ld, None, http_html))

        # Tabela HTML estática
        rec_tbl = _infer_html_table_recipe(http_html, clean_url, default_broadcaster, default_prefix, use_playwright=False)
        if rec_tbl:
            candidate_recipes.append(("Tabela HTML Estruturada", rec_tbl, None, http_html))

        # Cards HTML estáticos
        rec_card = _infer_html_cards_recipe(http_html, clean_url, default_broadcaster, default_prefix, use_playwright=False)
        if rec_card:
            candidate_recipes.append(("Cards Esportivos HTML", rec_card, None, http_html))

    # Testa rapidamente se já obtivemos eventos bons sem precisar de Playwright (a menos que usuário pediu modo visual)
    best_eval: Optional[Dict[str, Any]] = None
    for label, rec, pjson, phtml in candidate_recipes:
        evs, _ = execute_recipe(
            rec, clean_url, filter_by_date=False,
            default_broadcaster=default_broadcaster, default_prefix=default_prefix,
            prefetched_json=pjson, prefetched_html=phtml,
        )
        if evs and (best_eval is None or len(evs) > len(best_eval["events"])):
            best_eval = {"label": label, "recipe": rec, "events": evs, "pjson": pjson, "phtml": phtml}

    # 3. Se não achou eventos (provável SPA/JS dinâmico) OU o usuário pediu modo visual, aciona Playwright + XHR Sniffer + Screenshot!
    pw_html = http_html
    if direct_json is None and (best_eval is None or len(best_eval["events"]) == 0 or force_visible):
        pw_res = fetch_page_with_playwright(
            clean_url,
            headless_override=(False if force_visible else None),
            capture_xhr=True,
            capture_screenshot=True,
            wait_ms=2200,
        )
        if pw_res["success"]:
            used_playwright = True
            used_headless = pw_res["used_headless"]
            pw_html = pw_res["html"]
            page_title = pw_res["title"] or page_title
            xhr_captured = pw_res["xhr_json"]
            screenshot_b64 = pw_res.get("screenshot_b64", "")

            # Analisa APIs XHR/JSON interceptadas!
            for x in xhr_captured:
                arr_cands = _find_best_json_array(x.get("data"))
                if arr_cands:
                    best_path, best_items, _ = arr_cands[0]
                    rec_xhr = _infer_json_recipe(x["url"], best_path, best_items, default_broadcaster, default_prefix)
                    evs, _ = execute_recipe(
                        rec_xhr, x["url"], filter_by_date=False,
                        default_broadcaster=default_broadcaster, default_prefix=default_prefix,
                        prefetched_json=x["data"],
                    )
                    if evs and (best_eval is None or len(evs) >= len(best_eval["events"])):
                        best_eval = {
                            "label": "API JSON Interna Interceptada (XHR/Fetch)",
                            "recipe": rec_xhr,
                            "events": evs,
                            "pjson": x["data"],
                            "phtml": None,
                        }

            # Analisa JSON-LD, Tabela e Cards no DOM renderizado
            if "application/ld+json" in pw_html:
                rec_ld_pw = {
                    "strategy": "json_ld",
                    "endpoint": clean_url,
                    "field_mapping": {},
                    "default_broadcaster": default_broadcaster,
                    "default_prefix": default_prefix,
                    "use_playwright": True,
                }
                evs, _ = execute_recipe(rec_ld_pw, clean_url, filter_by_date=False, default_broadcaster=default_broadcaster, default_prefix=default_prefix, prefetched_html=pw_html)
                if evs and (best_eval is None or len(evs) > len(best_eval["events"])):
                    best_eval = {"label": "JSON-LD Renderizado (Playwright)", "recipe": rec_ld_pw, "events": evs, "pjson": None, "phtml": pw_html}

            for fn, lbl in (
                (_infer_html_table_recipe, "Tabela Dinâmica Renderizada (Playwright)"),
                (_infer_html_cards_recipe, "Cards Dinâmicos Renderizados (Playwright)"),
            ):
                rc = fn(pw_html, clean_url, default_broadcaster, default_prefix, use_playwright=True)
                if rc:
                    evs, _ = execute_recipe(rc, clean_url, filter_by_date=False, default_broadcaster=default_broadcaster, default_prefix=default_prefix, prefetched_html=pw_html)
                    if evs and (best_eval is None or len(evs) > len(best_eval["events"])):
                        best_eval = {"label": lbl, "recipe": rc, "events": evs, "pjson": None, "phtml": pw_html}
        elif not http_html:
            return {"success": False, "error": f"Não foi possível acessar a URL: {pw_res.get('error')}"}

    # 4. Camada 4 Opcional: Gemini AI para instrução complexa ou refinamento
    used_ai = False
    ai_explanation = ""
    if is_gemini_available() and (user_instruction.strip() or feedback.strip() or best_eval is None):
        xhr_summaries = []
        for x in xhr_captured[:5]:
            sample_str = json.dumps(x.get("data"), ensure_ascii=False)[:800]
            xhr_summaries.append({"url": x["url"], "sample": sample_str})
        if direct_json is not None:
            xhr_summaries.insert(0, {"url": clean_url, "sample": json.dumps(direct_json, ensure_ascii=False)[:1200]})

        ai_rec = _synthesize_recipe_with_gemini(
            url=clean_url,
            user_instruction=user_instruction,
            default_broadcaster=default_broadcaster,
            default_prefix=default_prefix,
            html_snippet=_compact_html_for_ai(pw_html) if pw_html else "",
            xhr_summaries=xhr_summaries,
            feedback=feedback,
            previous_recipe=previous_recipe or (best_eval["recipe"] if best_eval else None),
            operator=operator,
        )
        if ai_rec and isinstance(ai_rec, dict) and ai_rec.get("strategy"):
            ai_explanation = ai_rec.pop("explanation", "")
            # Dry-run da receita proposta pela IA
            pjson_for_ai = direct_json if ai_rec.get("endpoint") == clean_url and direct_json is not None else None
            if pjson_for_ai is None and ai_rec.get("strategy") == "json_api":
                for x in xhr_captured:
                    if x["url"] == ai_rec.get("endpoint"):
                        pjson_for_ai = x["data"]
                        break
            ai_evs, _ = execute_recipe(
                ai_rec,
                clean_url,
                filter_by_date=False,
                default_broadcaster=default_broadcaster,
                default_prefix=default_prefix,
                prefetched_json=pjson_for_ai,
                prefetched_html=pw_html if ai_rec.get("strategy") != "json_api" else None,
            )
            if ai_evs and (best_eval is None or len(ai_evs) >= len(best_eval["events"]) or feedback.strip()):
                used_ai = True
                best_eval = {
                    "label": f"Receita Sintetizada por IA ({ai_rec['strategy']})",
                    "recipe": ai_rec,
                    "events": ai_evs,
                }

    # Aplica filtros simples de palavras-chave caso o usuário tenha pedido algo específico sem IA
    if best_eval and feedback.strip() and not used_ai:
        m_only = re.search(r"(?:apenas|somente|filtrar)\s+([A-Za-zÀ-ÿ0-9 +\-]+)", feedback, re.IGNORECASE)
        if m_only:
            kw = m_only.group(1).strip()
            best_eval["recipe"].setdefault("filter_keywords", [])
            if kw not in best_eval["recipe"]["filter_keywords"]:
                best_eval["recipe"]["filter_keywords"].append(kw)
            evs_filtered, _ = execute_recipe(
                best_eval["recipe"],
                clean_url,
                filter_by_date=False,
                default_broadcaster=default_broadcaster,
                default_prefix=default_prefix,
                prefetched_json=best_eval.get("pjson"),
                prefetched_html=best_eval.get("phtml"),
            )
            best_eval["events"] = evs_filtered

    discovered_apis = [{"url": x["url"], "status": x["status"], "size": x.get("size", 0)} for x in xhr_captured]
    if direct_json is not None:
        discovered_apis.insert(0, {"url": clean_url, "status": 200, "size": len(json.dumps(direct_json))})

    if not best_eval or not best_eval["events"]:
        return {
            "success": False,
            "page_title": page_title,
            "discovered_apis": discovered_apis,
            "screenshot_b64": screenshot_b64,
            "used_playwright": used_playwright,
            "used_headless": used_headless,
            "used_ai": used_ai,
            "recipe": best_eval["recipe"] if best_eval else {
                "strategy": "playwright_dom",
                "endpoint": clean_url,
                "row_selector": "",
                "field_mapping": {},
                "default_broadcaster": default_broadcaster,
                "default_prefix": default_prefix,
                "use_playwright": True,
            },
            "preview_events": [],
            "confidence": 15,
            "analysis_summary": (
                "A página foi acessada, mas nenhum evento esportivo estruturado foi extraído automaticamente. "
                "Dica: verifique se a URL aponta diretamente para a aba de 'Jogos/Programação', forneça a URL de uma API JSON listada acima ou configure a chave Gemini em Configurações."
            ),
            "error": "Nenhum evento esportivo identificado automaticamente nesta URL.",
        }

    events = best_eval["events"]
    # Cálculo de confiança baseado em preenchimento dos 6 campos canônicos
    filled_scores = []
    for ev in events[:15]:
        sc = 40
        if ev.get("event_date"):
            sc += 15
        if ev.get("event_time") and ev["event_time"] != "00:00":
            sc += 15
        if ev.get("broadcaster") and ev["broadcaster"] != "A Definir":
            sc += 15
        if ev.get("championship") and "COMPETICAO OFICIAL" not in ev["championship"]:
            sc += 15
        filled_scores.append(sc)
    confidence = int(sum(filled_scores) / max(1, len(filled_scores)))

    summary = ai_explanation or (
        f"Aprendizado concluído via {best_eval['label']}! "
        f"Foram identificados {len(events)} evento(s) mapeados nas 6 colunas canônicas."
    )

    logger.info(f"Site Learner concluiu '{clean_url}': estratégia={best_eval['recipe']['strategy']}, eventos={len(events)}, confiança={confidence}%")

    return {
        "success": True,
        "page_title": page_title,
        "strategy_label": best_eval["label"],
        "recipe": best_eval["recipe"],
        "preview_events": events[:40],
        "total_extracted": len(events),
        "discovered_apis": discovered_apis,
        "screenshot_b64": screenshot_b64,
        "used_playwright": used_playwright,
        "used_headless": used_headless,
        "used_ai": used_ai,
        "confidence": min(100, confidence),
        "analysis_summary": summary,
    }

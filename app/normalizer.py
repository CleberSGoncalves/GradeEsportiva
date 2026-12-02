# app/normalizer.py
"""
Motor de Normalização Canônica e Deduplicação da Grade Esportiva.
Garante aderência estrita às 6 colunas canônicas do Blueprint, aplica o Dicionário
de Prefixos de Modalidade (FUT, VOL, FSA, BAS, MTC, AUT, SRF, VOP, SKT, TEN/TEM, TEP, TMS),
normaliza emissoras via aliases e calcula a chave composta de deduplicação:
(DATA, HORA, TIME CASA, EMISSORA).
"""
import re
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Optional, Tuple

from app.config import TIMEZONE_NAME
from app.database import get_conn, DEFAULT_PREFIXES, DEFAULT_BROADCASTER_ALIASES

BRT = ZoneInfo(TIMEZONE_NAME)

MATCH_SPLIT_RE = re.compile(
    r"\s+(?:x|X|vs\.?|VS\.?|v\.|contra)\s+",
)
NOISE_SEGMENTS_RE = re.compile(
    r"\b(?:ao\s+vivo|live|transmiss[aã]o|oficial|completo|completa|melhores\s+momentos|hd|4k|com\s+imagens|rodada\s*\d*|jogo\s*\d*|fase\s+de\s+grupos|\d+[ªº°]\s*rodada|\d+\s*avos\s+de\s+final|oitavas\s+de\s+final|quartas\s+de\s+final|semifinal|final|20\d{2}|2\d/2\d)\b",
    re.IGNORECASE,
)

# Palavras que identificam programas de debate/noticiário/entrevista (NÃO são partidas esportivas)
NON_EVENT_SHOW_PATTERNS = re.compile(
    r"(?:"
    r"\b(?:geral\s+caz[eé]tv|central\s+do\s+\w+|quadra\s+aberta|resenha|podcast|coletiva|"
    r"entrevist\w*|bate-?papo|conversa\s+com|debate|react|pr[eé]-?jogo|p[oó]s-?jogo|"
    r"an[aá]lise|bastidores|not[ií]cias|mercado\s+da\s+bola|giro\s+da\s+rodada|cortes|"
    r"quem\s+vai\s+escapar|rebaixamento|segue\s+na\s+lideran[çc]a|pr[oó]ximo\s+dos\s+\d+|"
    r"muito\s+mais|tudo\s+sobre|opini[aã]o|mesa\s+redonda|esporte\s+espetacular|"
    r"globo\s+esporte|sportscenter|linha\s+de\s+passe|sele[çc][aã]o\s+sportv|t[aá]\s+na\s+[aá]rea|"
    r"redac[aã]o\s+sportv|troca\s+de\s+passes|boleiragem|bem\s+amigos|document[aá]rio|"
    r"sorteio\s+d[aeo]s?|cerim[oô]nia\s+de)\b"
    r"|[?!]{1}"
    r")",
    re.IGNORECASE,
)

# Prioridade absoluta quando o nome da modalidade aparece explicitamente no texto
EXPLICIT_SPORT_OVERRIDES: List[Tuple[str, str]] = [
    ("BAS", r"\b(?:basquete|basketball|nbb|nba|wnba|lbf|euroliga|bcla)\b"),
    ("VOP", r"\b(?:v[oô]lei\s+de\s+praia|beach\s+volley)\b"),
    ("VOL", r"\b(?:v[oô]lei|volei|voleibol|superliga|vnl|nations\s+league\s+v[oô]lei)\b"),
    ("FSA", r"\b(?:futsal|lnf|liga\s+nacional\s+de\s+futsal)\b"),
    ("TMS", r"\b(?:t[eê]nis\s+de\s+mesa|table\s+tennis|wtt)\b"),
    ("TEP", r"\b(?:beach\s+tennis|bt400)\b"),
    ("TEN", r"\b(?:t[eê]nis|tennis|atp|wta|rio\s+open|davis\s+cup|roland\s+garros|wimbledon|us\s+open|australian\s+open)\b"),
    ("MTC", r"\b(?:motogp|moto2|moto3|moto1000gp|motociclismo|superbike|motocross)\b"),
    ("AUT", r"\b(?:stock\s+car|e-?stock|copa\s+truck|porsche\s+cup|f[oó]rmula\s*1|formula\s*1|\bf1\b|automobilismo|nascar|indycar|rally)\b"),
    ("SRF", r"\b(?:surfe|surf|\bwsl\b|championship\s+tour)\b"),
    ("SKT", r"\b(?:skate|skateboarding|\bstu\b|street\s+league)\b"),
]


def is_editorial_or_non_match_title(title: str, allow_individual: bool = False) -> bool:
    """
    Retorna True se o título for claramente programa de debate, noticiário, clickbait ou
    frase editorial (ex: 'A ÚLTIMA PROMETE! QUEM VAI ESCAPAR DO REBAIXAMENTO'),
    e NÃO uma transmissão de partida/evento esportivo real.
    """
    t = re.sub(r"\s+", " ", str(title or "")).strip()
    if not t:
        return True
    has_matchup = bool(MATCH_SPLIT_RE.search(t))
    if has_matchup:
        # Mesmo com 'x', descarta pré-jogo/pós-jogo/react/cortes/melhores momentos/compacto/esquenta
        if re.search(
            r"\b(?:pr[eé]-?jogo|p[oó]s-?jogo|esquenta|react|melhores\s+momentos|cortes|gols\s+de|"
            r"compacto|resumo|bastidores|zona\s+mista|coletiva|an[aá]lise|entrevist\w*|treino\s+aberto|aquecimento)\b",
            t,
            re.IGNORECASE,
        ):
            return True
        return False

    # Sem confronto "A x B":
    if NON_EVENT_SHOW_PATTERNS.search(t):
        return True
    if not allow_individual:
        # Modalidade coletiva (futebol, basquete, vôlei, futsal) sem confronto A x B não é partida!
        return True
    # Mesmo em esporte individual, frase longa tipo manchete jornalística não é evento
    if len(t.split()) > 10 and not re.search(r"\b(?:etapa|corrida|gp|grande\s+pr[eê]mio|classifica[çc][aã]o|treino|bateria|final|stock|f1|motogp|wsl|stu)\b", t, re.IGNORECASE):
        return True
    return False


def strip_accents(text: str) -> str:
    if not text:
        return ""
    nfkd = unicodedata.normalize("NFKD", str(text))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_slug(text: str) -> str:
    clean = strip_accents(text or "").lower().strip()
    clean = re.sub(r"[^a-z0-9]+", " ", clean)
    return re.sub(r"\s+", " ", clean).strip()


def load_prefix_dictionary() -> List[Dict[str, Any]]:
    try:
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM prefix_dictionary ORDER BY code ASC").fetchall()
            if rows:
                return [dict(r) for r in rows]
    except Exception:
        pass
    return list(DEFAULT_PREFIXES)


def load_broadcaster_aliases() -> Dict[str, str]:
    aliases = {a["alias"].lower(): a["canonical"] for a in DEFAULT_BROADCASTER_ALIASES}
    try:
        with get_conn() as conn:
            rows = conn.execute("SELECT alias, canonical FROM broadcaster_aliases").fetchall()
            for r in rows:
                aliases[r["alias"].lower().strip()] = r["canonical"].strip()
    except Exception:
        pass
    return aliases


def normalize_broadcaster(raw: str) -> str:
    if not raw:
        return "A Definir"
    text = re.sub(r"\s+", " ", str(raw)).strip()
    if not text:
        return "A Definir"
    aliases = load_broadcaster_aliases()
    low = text.lower()
    if low in aliases:
        return aliases[low]
    slug = normalize_slug(text)
    if slug in aliases:
        return aliases[slug]
    # Checa correspondência parcial exata para aliases conhecidos
    for alias_key, canonical in aliases.items():
        if low == alias_key:
            return canonical
    return text


def normalize_date_and_time(
    raw_date: Optional[str] = None,
    raw_time: Optional[str] = None,
    fallback_date: Optional[datetime] = None,
) -> Tuple[str, str, str]:
    """
    Converte datas/horários diversos para:
      - event_date: 'DD/MM/AAAA'
      - event_date_iso: 'YYYY-MM-DD'
      - event_time: 'HH:MM' (Horário de Brasília)
    """
    ref = fallback_date or (datetime.now(BRT) - timedelta(days=1))
    dt_obj: Optional[datetime] = None
    time_str = ""

    raw_d = str(raw_date or "").strip()
    raw_t = str(raw_time or "").strip()

    # 1. ISO 8601 completo (ex: 2026-03-25T22:00:00Z ou 2026-03-25T19:00:00-03:00)
    if raw_d and ("T" in raw_d or re.match(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}", raw_d)):
        try:
            iso_norm = raw_d.replace("Z", "+00:00")
            parsed = datetime.fromisoformat(iso_norm)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(BRT)
            dt_obj = parsed
            if not raw_t:
                time_str = parsed.strftime("%H:%M")
        except Exception:
            pass

    # 2. Formatos DD/MM/AAAA ou DD-MM-AAAA ou YYYY-MM-DD
    if dt_obj is None and raw_d:
        m_br = re.search(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", raw_d)
        m_iso = re.search(r"(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})", raw_d)
        m_short = re.search(r"\b(\d{1,2})[/.-](\d{1,2})\b", raw_d)
        try:
            if m_iso:
                y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
                dt_obj = datetime(y, mo, d, tzinfo=BRT)
            elif m_br:
                d, mo, y = int(m_br.group(1)), int(m_br.group(2)), int(m_br.group(3))
                if y < 100:
                    y += 2000
                dt_obj = datetime(y, mo, d, tzinfo=BRT)
            elif m_short:
                d, mo = int(m_short.group(1)), int(m_short.group(2))
                dt_obj = datetime(ref.year, mo, d, tzinfo=BRT)
        except ValueError:
            dt_obj = None

    if dt_obj is None:
        dt_obj = ref

    # 3. Extração do horário HH:MM
    if raw_t:
        if "T" in raw_t:
            try:
                parsed_t = datetime.fromisoformat(raw_t.replace("Z", "+00:00"))
                if parsed_t.tzinfo is not None:
                    parsed_t = parsed_t.astimezone(BRT)
                time_str = parsed_t.strftime("%H:%M")
            except Exception:
                pass
        if not time_str:
            m_t = re.search(r"(\d{1,2})\s*[:hH]\s*(\d{2})", raw_t)
            if m_t:
                hh, mm = int(m_t.group(1)), int(m_t.group(2))
                if 0 <= hh <= 23 and 0 <= mm <= 59:
                    time_str = f"{hh:02d}:{mm:02d}"
            else:
                m_h = re.search(r"\b(\d{1,2})h\b", raw_t, re.IGNORECASE)
                if m_h:
                    hh = int(m_h.group(1))
                    if 0 <= hh <= 23:
                        time_str = f"{hh:02d}:00"

    if not time_str and raw_d:
        m_t2 = re.search(r"\b(\d{1,2})\s*[:hH]\s*(\d{2})\b", raw_d)
        if m_t2:
            hh, mm = int(m_t2.group(1)), int(m_t2.group(2))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                time_str = f"{hh:02d}:{mm:02d}"

    if not time_str:
        time_str = "00:00"

    return dt_obj.strftime("%d/%m/%Y"), dt_obj.strftime("%Y-%m-%d"), time_str


def infer_prefix_and_championship(
    raw_championship: str,
    context_text: str = "",
    default_prefix: str = "",
) -> Tuple[str, str, bool]:
    """
    Aplica o Dicionário de Prefixos Canônicos:
      Retorna (prefix_code, canonical_championship, is_individual)
      Exemplo: ('FUT', 'FUT BRASILEIRO A', False)
    """
    prefixes = load_prefix_dictionary()
    prefix_map = {p["code"].upper(): p for p in prefixes}

    comp_clean = re.sub(r"\s+", " ", str(raw_championship or "")).strip()
    comp_upper = comp_clean.upper()

    # 1. Verifica se já começa com um prefixo canônico válido
    detected_code = ""
    parts = comp_upper.split(" ", 1)
    if parts and parts[0] in prefix_map:
        detected_code = parts[0]
        body = parts[1].strip() if len(parts) > 1 else ""
    else:
        body = comp_upper

    # 1b. Prioridade absoluta para menção explícita de modalidade (evita "COPA DO MUNDO DE BASQUETE" virar FUT!)
    full_text_raw = f"{comp_clean} {context_text}"
    if not detected_code:
        for exp_code, exp_pat in EXPLICIT_SPORT_OVERRIDES:
            if exp_code in prefix_map and re.search(exp_pat, full_text_raw, re.IGNORECASE):
                detected_code = exp_code
                break

    # 2. Caso não tenha prefixo explícito, busca por palavras-chave no campeonato e no contexto
    if not detected_code:
        haystack = normalize_slug(f"{comp_clean} {context_text}")
        best_code = ""
        best_score = 0
        for p in prefixes:
            kws = [normalize_slug(k) for k in str(p.get("keywords", "")).split(",") if k.strip()]
            score = 0
            for kw in kws:
                if kw and re.search(rf"\b{re.escape(kw)}\b", haystack):
                    score += max(2, len(kw.split()) * 2)
                elif kw and len(kw) >= 4 and kw in haystack:
                    score += 1
            if score > best_score:
                best_score = score
                best_code = p["code"].upper()
        if best_code:
            detected_code = best_code

    # 3. Fallback para default_prefix da fonte ou FUT
    if not detected_code:
        dp = (default_prefix or "").upper().strip()
        detected_code = dp if dp in prefix_map else "FUT"

    # Normalização de nomes comuns brasileiros para padrão canônico conciso
    body_norm = _beautify_competition_name(body, detected_code)
    canonical = f"{detected_code} {body_norm}".strip() if body_norm else detected_code
    is_individual = bool(prefix_map.get(detected_code, {}).get("is_individual", 0))
    return detected_code, canonical, is_individual


def _beautify_competition_name(body_upper: str, prefix_code: str) -> str:
    b = re.sub(r"#\S+", "", (body_upper or ""))
    b = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+", " ", b)
    b = re.sub(r"\s+", " ", b).strip(" -|:/")
    # Remove preposição solta no início (ex: "FINAL DO PAULISTÃO" -> "DO PAULISTÃO" -> "PAULISTÃO")
    b = re.sub(r"^(?:DO|DA|DOS|DAS|DE)\s+", "", b).strip()
    if not b:
        return "COMPETICAO OFICIAL"
    # Limpa redundâncias comuns
    replacements = [
        (r"^CAMPEONATO\s+BRASILEIRO\s+S[ÉE]RIE\s+([A-D])\b.*", r"BRASILEIRO \1"),
        (r"^BRASILEIR[ÃA]O\s+(?:BETANO\s+|ASSA[ÍI]\s+|SUPERBET\s+)?S[ÉE]RIE\s+([A-D])\b.*", r"BRASILEIRO \1"),
        (r"^BRASILEIR[ÃA]O\s+S[ÉE]RIE\s+([A-D])\b.*", r"BRASILEIRO \1"),
        (r"^CAMPEONATO\s+BRASILEIRO$", "BRASILEIRO A"),
        (r"^CAMPEONATO\s+PAULISTA\b.*", "PAULISTA"),
        (r"^PAULIST[ÃA]O\b.*", "PAULISTA"),
        (r"^CAMPEONATO\s+CARIOCA\b.*", "CARIOCA"),
        (r"^CAMPEONATO\s+MINEIRO\b.*", "MINEIRO"),
        (r"^CAMPEONATO\s+GA[ÚU]CHO\b.*", "GAUCHO"),
        (r"^CAMPEONATO\s+ITALIANO\b.*", "ITALIANO"),
        (r"^S[ÉE]RIE\s+A\s+ITALIANA\b.*", "ITALIANO"),
        (r"^LALIGA\b.*", "LA LIGA"),
        (r"^COPA\s+DO\s+MUNDO\s+SUB-?(\d+)\b.*", r"MUNDIAL SUB-\1"),
        (r"^ELIMINAT[ÓO]RIAS\s+DA\s+COPA\s+DO\s+MUNDO\s+DE\s+BASQUETE\b.*", "ELIMINATORIAS COPA DO MUNDO"),
        (r"^COPA\s+DO\s+BRASIL\b.*", "COPA DO BRASIL"),
        (r"^COPA\s+LIBERTADORES\b.*", "LIBERTADORES"),
        (r"^CONMEBOL\s+LIBERTADORES\b.*", "LIBERTADORES"),
        (r"^COPA\s+SUL-?AMERICANA\b.*", "SUL-AMERICANA"),
        (r"^SUPERLIGA\s+MASCULINA\b.*", "SUPERLIGA M"),
        (r"^SUPERLIGA\s+FEMININA\b.*", "SUPERLIGA F"),
        (r"^LIGA\s+NACIONAL\s+DE\s+FUTSAL\b.*", "LIGA NACIONAL"),
        (r"^NOVO\s+BASQUETE\s+BRASIL\b.*", "NBB"),
        (r"^T[ÊE]NIS\s+DE\s+MESA\s+", ""),
        (r"^FUTEBOL\s+DE\s+CAMPO\s+", ""),
        (r"^V[ÔO]LEI\s+DE\s+QUADRA\s+", ""),
    ]
    for pat, repl in replacements:
        if re.match(pat, b):
            b = re.sub(pat, repl, b)
            break
    # Remove ruídos de temporada/rodada/fase no final (ex: "26/27", "13ª", "16 AVOS DE FINAL", "2026")
    b = re.sub(r"\b(?:20\d{2}|2\d/2\d|\d+[ªº°]\s*(?:RODADA|ETAPA)?|\d+\s*AVOS\s+DE\s+FINAL|OITAVAS\s+DE\s+FINAL|QUARTAS\s+DE\s+FINAL)\b", "", b)
    b = re.sub(r"\s+", " ", b).strip(" -|:/")
    # Se começar repetindo o prefixo
    if b.startswith(f"{prefix_code} "):
        b = b[len(prefix_code) + 1:].strip()
    return b[:60] or "COMPETICAO OFICIAL"


def parse_match_title(title: str) -> Tuple[str, str, str]:
    """
    Decompõe títulos de transmissão (YouTube / EPG) em:
      (home_team, away_team, inferred_competition)
    Ex: "Corinthians x Palmeiras | Ao Vivo | Brasileirão Série A"
      -> ("Corinthians", "Palmeiras", "Brasileirão Série A")
    """
    raw = re.sub(r"\s+", " ", str(title or "")).strip()
    if not raw:
        return "", "", ""

    segments = [s.strip() for s in re.split(r"\s*[|•—–]\s*|\s+-\s+", raw) if s.strip()]
    match_seg = ""
    other_segs: List[str] = []

    for seg in segments:
        if not match_seg and MATCH_SPLIT_RE.search(seg):
            match_seg = seg
        else:
            cleaned = NOISE_SEGMENTS_RE.sub("", seg).strip(" -|:/()[]")
            if cleaned:
                other_segs.append(cleaned)

    home, away = "", ""
    if match_seg:
        # Remove hashtags e emojis/símbolos decorativos do segmento do confronto
        match_seg = re.sub(r"#\S+", "", match_seg).strip()
        parts = MATCH_SPLIT_RE.split(match_seg, maxsplit=1)
        if len(parts) == 2:
            raw_h_part, raw_a_part = parts[0].strip(), parts[1].strip()

            # Se houver prefixo antes de ':' (ex: "TÊNIS DE MESA (SOM AMBIENTE): BRASIL",
            # "JOGO COMPLETO: ESPANYOL", "FUTEBOL FEMININO: CORINTHIANS"), extrai só o time após o último ':'
            # (preservando horários com dígitos tipo 21:30).
            colon_h = list(re.finditer(r"(?<!\d):(?!\d)", raw_h_part))
            if colon_h:
                prefix_before_colon = raw_h_part[:colon_h[-1].start()].strip()
                candidate_home = raw_h_part[colon_h[-1].end():].strip()
                if candidate_home:
                    raw_h_part = candidate_home
                    # Mantém informação útil de campeonato caso não haja outros segmentos
                    if prefix_before_colon and not other_segs:
                        cleaned_pref = NOISE_SEGMENTS_RE.sub("", prefix_before_colon).strip(" -|:/()[]")
                        if cleaned_pref:
                            other_segs.append(cleaned_pref)

            # Se houver ':' após o visitante (ex: "SUÉCIA: COPA DO MUNDO"), separa time de campeonato
            colon_a = re.search(r"(?<!\d):(?!\d)", raw_a_part)
            if colon_a:
                candidate_away = raw_a_part[:colon_a.start()].strip()
                suffix_after_colon = raw_a_part[colon_a.end():].strip()
                if candidate_away:
                    raw_a_part = candidate_away
                    if suffix_after_colon:
                        cleaned_suf = NOISE_SEGMENTS_RE.sub("", suffix_after_colon).strip(" -|:/()[]")
                        if cleaned_suf:
                            other_segs.insert(0, cleaned_suf)

            # Remove placar colado no 'X' apenas quando ambos os lados têm placar (ex: "FLAMENGO 2 X 1 PALMEIRAS")
            m_sh = re.match(r"^(.+?)\s+(\d{1,3})$", raw_h_part)
            m_sa = re.match(r"^(\d{1,3})\s+(.+)$", raw_a_part)
            if m_sh and m_sa:
                raw_h_part = m_sh.group(1).strip()
                raw_a_part = m_sa.group(2).strip()

            home = _clean_team_name(raw_h_part)
            away = _clean_team_name(raw_a_part)
    else:
        # Evento individual (Stock Car, Surfe, MotoGP, etc.)
        first_clean = NOISE_SEGMENTS_RE.sub("", segments[0] if segments else raw).strip(" -|:/")
        home = first_clean[:120]
        away = ""

    comp = " ".join(other_segs[:2]).strip()
    return home, away, comp


_TEAM_PAREN_NOISE_RE = re.compile(
    r"[\[\(][^\]\)]*(?:"
    r"ao\s+vivo|live|hd|full\s*hd|4k|som\s+ambiente|sem\s+narra[cç][aã]o|sinal\s+limpo|"
    r"com\s+imagens|c[aâ]mera|transmiss[aã]o|narra[cç][aã]o|jogo\s+completo|completo|"
    r"melhores\s+momentos|reprise|jogo\s*\d+|ida|volta|exclusivo|gr[aá]tis"
    r")[^\]\)]*[\]\)]",
    re.IGNORECASE,
)

_TEAM_LEADING_LABEL_RE = re.compile(
    r"^(?:"
    r"ao\s+vivo(?:\s+com\s+imagens)?|live|transmiss[aã]o(?:\s+oficial|\s+completa|\s+ao\s+vivo)?|"
    r"jogo\s+completo|evento\s+completo|partida\s+completa|com\s+imagens|"
    r"som\s+ambiente|sem\s+narra[cç][aã]o|sinal\s+limpo|"
    r"t[eê]nis\s+de\s+mesa|v[oô]lei\s+de\s+praia|beach\s+tennis|futebol\s+de\s+areia|"
    r"futebol\s+feminino|futebol\s+masculino|basquete\s+feminino|basquete\s+masculino|"
    r"v[oô]lei\s+feminino|v[oô]lei\s+masculino"
    r")\s*(?:[:\-–—!|]\s*|\s+)",
    re.IGNORECASE,
)


def _clean_team_name(name: str) -> str:
    txt = str(name or "").strip()
    if not txt:
        return ""
    # Remove hashtags e emojis/pictogramas decorativos (mantendo acentos latinos)
    txt = re.sub(r"#\S+", "", txt)
    txt = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+", " ", txt)
    # Se ainda houver prefixo editorial/modalidade antes de ':' (ex: "TÊNIS DE MESA (SOM AMBIENTE): BRASIL"),
    # mantém somente o nome do time após o último ':' não numérico.
    colons = list(re.finditer(r"(?<!\d):(?!\d)", txt))
    if colons:
        after_colon = txt[colons[-1].end():].strip()
        if after_colon:
            txt = after_colon
    # Remove tags entre parênteses/colchetes de transmissão (ex: "(SOM AMBIENTE)", "(COM IMAGENS)", "[AO VIVO]")
    txt = _TEAM_PAREN_NOISE_RE.sub("", txt)
    # Remove exclamação de chamada inicial tipo "AO VIVO! BRASIL" ou "AGORA! FLAMENGO"
    txt = re.sub(
        r"^(?:ao\s+vivo|live|agora|hoje|aten[cç][aã]o|imperd[ií]vel|joga[cç]o|cl[aá]ssico|decis[aã]o|final|semifinal|estreia)\b[^!]*!\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    )
    # Remove rótulos iniciais repetidos (ex: "TÊNIS DE MESA BRASIL", "SOM AMBIENTE BRASIL", "AO VIVO BRASIL")
    for _ in range(3):
        new_txt = _TEAM_LEADING_LABEL_RE.sub("", txt).strip()
        if new_txt == txt or not new_txt:
            break
        txt = new_txt
    txt = NOISE_SEGMENTS_RE.sub("", txt)
    txt = re.sub(r"^\d+\s*[°ºª]?\s*[-:]\s*", "", txt)
    txt = re.sub(r"\s+", " ", txt).strip(" -|:/•–—!?,.")
    return txt[:120]


def compute_dedup_key(event_date: str, event_time: str, home_team: str, broadcaster: str) -> str:
    """Chave composta canônica do Blueprint: (DATA, HORA, TIME CASA, EMISSORA)."""
    return "|".join([
        (event_date or "").strip(),
        (event_time or "00:00").strip(),
        normalize_slug(home_team),
        normalize_slug(broadcaster),
    ])


def normalize_event_record(
    raw: Dict[str, Any],
    default_broadcaster: str = "",
    default_prefix: str = "",
    fallback_date: Optional[datetime] = None,
    source_slug: str = "",
    source_name: str = "",
) -> Optional[Dict[str, Any]]:
    """
    Converte qualquer registro bruto de conector para o dicionário canônico validado,
    pronto para inserção no SQLite e exportação Excel.
    """
    raw_date = raw.get("DATA") or raw.get("event_date") or raw.get("date") or raw.get("start_time") or ""
    raw_time = raw.get("HORA") or raw.get("event_time") or raw.get("time") or ""
    raw_broadcaster = raw.get("EMISSORA") or raw.get("broadcaster") or raw.get("channel") or default_broadcaster
    raw_home = raw.get("TIME CASA") or raw.get("home_team") or raw.get("home") or ""
    raw_away = raw.get("TIME VISITANTE") or raw.get("away_team") or raw.get("away") or ""
    raw_comp = raw.get("CAMPEONATO") or raw.get("championship") or raw.get("competition") or ""
    raw_title = raw.get("raw_title") or raw.get("title") or ""

    if not raw_home and raw_title:
        parsed_h, parsed_a, parsed_c = parse_match_title(raw_title)
        raw_home = parsed_h
        if not raw_away:
            raw_away = parsed_a
        if not raw_comp:
            raw_comp = parsed_c

    home_team = _clean_team_name(raw_home)
    away_team = _clean_team_name(raw_away)
    if not home_team:
        return None

    event_date, event_date_iso, event_time = normalize_date_and_time(raw_date, raw_time, fallback_date=fallback_date)
    broadcaster = normalize_broadcaster(raw_broadcaster)

    prefix_code, canonical_comp, is_individual = infer_prefix_and_championship(
        raw_comp,
        context_text=f"{raw_title} {home_team} {away_team} {broadcaster}",
        default_prefix=default_prefix,
    )

    if is_individual and away_team.lower() in ("", "-", "n/a", "tbd", "none", "null"):
        away_team = ""

    # Blindagem universal: impede frases editoriais/entrevistas entrarem como TIME CASA em esportes coletivos
    if not away_team and not is_individual and source_slug not in ("manual", "excel_import"):
        if is_editorial_or_non_match_title(raw_title or home_team, allow_individual=False):
            return None

    dedup_key = compute_dedup_key(event_date, event_time, home_team, broadcaster)

    return {
        "DATA": event_date,
        "event_date": event_date,
        "event_date_iso": event_date_iso,
        "EMISSORA": broadcaster,
        "broadcaster": broadcaster,
        "HORA": event_time,
        "event_time": event_time,
        "TIME CASA": home_team,
        "home_team": home_team,
        "TIME VISITANTE": away_team,
        "away_team": away_team,
        "CAMPEONATO": canonical_comp,
        "championship": canonical_comp,
        "prefix_code": prefix_code,
        "source_slug": raw.get("source_slug") or source_slug,
        "source_name": raw.get("source_name") or source_name,
        "source_url": str(raw.get("source_url") or raw.get("url") or "").strip(),
        "raw_title": str(raw_title or f"{home_team} x {away_team}".strip(" x")).strip(),
        "dedup_key": dedup_key,
    }

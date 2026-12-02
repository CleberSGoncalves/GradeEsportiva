# tests/test_normalizer_and_excel.py
import io
from pathlib import Path
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from app.database import init_database
from app.normalizer import (
    normalize_event_record,
    parse_match_title,
    infer_prefix_and_championship,
    normalize_broadcaster,
    compute_dedup_key,
    is_editorial_or_non_match_title,
)
from app.collectors.epg_collector import is_valid_brazil_broadcaster
from app.excel_exporter import (
    build_canonical_workbook_bytes,
    append_events_to_file,
    append_events_to_bytes,
    validate_master_excel_path,
)
from app.config import CANONICAL_COLUMNS


def setup_module():
    init_database()


def test_canonical_prefix_classification():
    cases = [
        ("Brasileirão Série A", "", "FUT", "FUT BRASILEIRO A", False),
        ("Superliga Masculina", "", "VOL", "VOL SUPERLIGA M", False),
        ("Liga Nacional de Futsal", "", "FSA", "FSA LIGA NACIONAL", False),
        ("Novo Basquete Brasil", "", "BAS", "BAS NBB", False),
        ("MotoGP Grande Prêmio", "", "MTC", "MTC MOTOGP", True),
        ("Stock Car Pro Series", "", "AUT", "AUT STOCK CAR", True),
        ("WSL CT Saquarema", "", "SRF", "SRF WSL CT", True),
        ("Circuito Brasileiro de Vôlei de Praia", "", "VOP", "VOP CIRCUITO", False),
        ("STU National Skate", "", "SKT", "SKT STU NATIONAL", True),
        ("Rio Open ATP 500", "", "TEN", "TEN RIO OPEN", False),
        ("Beach Tennis Circuito Mundial", "", "TEP", "TEP BEACH TENNIS", False),
        ("WTT Tênis de Mesa", "", "TMS", "TMS WTT", False),
    ]
    for raw_comp, ctx, exp_prefix, exp_start, exp_indiv in cases:
        code, canon, is_indiv = infer_prefix_and_championship(raw_comp, context_text=ctx)
        assert code == exp_prefix, f"Esperado {exp_prefix} para '{raw_comp}', obtido {code}"
        assert canon.startswith(exp_prefix + " "), f"Campeonato '{canon}' deve começar com '{exp_prefix} '"
        assert is_indiv == exp_indiv


def test_parse_youtube_title_and_broadcaster_aliases():
    home, away, comp = parse_match_title("Corinthians x Palmeiras | Ao Vivo | Brasileirão Série A | Rodada 5")
    assert home == "Corinthians"
    assert away == "Palmeiras"
    assert "Brasileirão" in comp

    h2, a2, c2 = parse_match_title("JOGO COMPLETO: ESPANYOL X GETAFE | LALIGA 26/27 | 14ª RODADA")
    assert h2 == "ESPANYOL"
    assert a2 == "GETAFE"
    assert "LALIGA" in c2

    assert normalize_broadcaster("Star+") == "Disney+"
    assert normalize_broadcaster("SporTV 1") == "SporTV"
    assert normalize_broadcaster("CazeTV") == "CazéTV"


def test_normalize_utc_to_brt_and_individual_sport():
    # 22:00 UTC em 25/03/2026 = 19:00 BRT em 25/03/2026
    ev = normalize_event_record({
        "DATA": "2026-03-25T22:00:00Z",
        "EMISSORA": "SporTV 1",
        "TIME CASA": "Corinthians",
        "TIME VISITANTE": "Palmeiras",
        "CAMPEONATO": "Campeonato Brasileiro Série A 2026",
    })
    assert ev is not None
    assert ev["DATA"] == "25/03/2026"
    assert ev["HORA"] == "19:00"
    assert ev["EMISSORA"] == "SporTV"
    assert ev["CAMPEONATO"] == "FUT BRASILEIRO A"

    # Esporte individual deve manter TIME VISITANTE vazio
    surf = normalize_event_record({
        "DATA": "25/03/2026",
        "HORA": "14:30",
        "EMISSORA": "SporTV 2",
        "TIME CASA": "Gabriel Medina",
        "TIME VISITANTE": "N/A",
        "CAMPEONATO": "WSL CT",
    })
    assert surf["prefix_code"] == "SRF"
    assert surf["TIME VISITANTE"] == ""


def test_excel_export_and_safe_append_zero_duplicates(tmp_path: Path):
    e1 = normalize_event_record({
        "DATA": "25/03/2026", "EMISSORA": "SporTV", "HORA": "19:00",
        "TIME CASA": "Corinthians", "TIME VISITANTE": "Palmeiras", "CAMPEONATO": "FUT BRASILEIRO A",
    })
    e2 = normalize_event_record({
        "DATA": "25/03/2026", "EMISSORA": "CazéTV", "HORA": "21:30",
        "TIME CASA": "Sesi Bauru", "TIME VISITANTE": "Cruzeiro", "CAMPEONATO": "VOL SUPERLIGA M",
    })

    # 1. Novo Excel canônico
    raw_bytes = build_canonical_workbook_bytes([e1, e1, e2])  # e1 duplicado intencionalmente
    wb = load_workbook(io.BytesIO(raw_bytes))
    ws = wb.active
    headers = [ws.cell(1, c).value for c in range(1, 7)]
    assert headers == CANONICAL_COLUMNS
    assert ws.max_row == 3  # 1 header + 2 únicos

    # 2. Append preservando estilos em Pasta1.xlsx existente
    pasta1 = tmp_path / "Pasta1.xlsx"
    wb_orig = Workbook()
    ws_orig = wb_orig.active
    ws_orig.title = "Historico"
    ws_orig.append(CANONICAL_COLUMNS)
    ws_orig.append(["25/03/2026", "SporTV", "19:00", "Corinthians", "Palmeiras", "FUT BRASILEIRO A"])
    ws_orig.cell(2, 1).font = Font(name="Arial", size=11, bold=True)
    ws_orig.cell(2, 1).fill = PatternFill(start_color="EEEEEE", end_color="EEEEEE", fill_type="solid")
    wb_orig.save(pasta1)

    val = validate_master_excel_path(str(pasta1))
    assert val["success"] is True
    assert val["existing_rows"] == 1

    # Append com 1 duplicado (e1) + 1 novo (e2)
    stats = append_events_to_file(str(pasta1), [e1, e2], create_backup=True)
    assert stats["appended"] == 1
    assert stats["duplicates_skipped"] == 1
    assert stats["backup_path"] and Path(stats["backup_path"]).exists()

    wb_after = load_workbook(pasta1)
    ws_after = wb_after.active
    assert ws_after.title == "Historico"
    assert ws_after.max_row == 3
    assert ws_after.cell(3, 4).value == "Sesi Bauru"
    # Verifica preservação de estilo copiado da linha anterior
    assert ws_after.cell(3, 1).font.name == "Arial"
    assert ws_after.cell(3, 1).font.bold is True

    # 3. Append em memória (upload)
    out_bytes, up_stats = append_events_to_bytes(pasta1.read_bytes(), [e1, e2])
    assert up_stats["appended"] == 0
    assert up_stats["duplicates_skipped"] == 2
    assert len(out_bytes) > 1000


def test_regression_screenshot_bugs_talkshows_prefix_us_rsns_and_comp_cleanup():
    # Bug 1: Programas de debate/manchete sem jogo devem ser filtrados
    assert is_editorial_or_non_match_title("A ÚLTIMA PROMETE! QUEM VAI ESCAPAR DO REBAIXAMENTO? GERAL CAZÉTV", allow_individual=False) is True
    assert is_editorial_or_non_match_title("CR7 CADA VEZ MAIS PRÓXIMO DOS 1000, AL HILAL SEGUE NA LIDERANÇA E MUITO MAIS | CENTRAL DO SAUDITÃO", allow_individual=False) is True
    assert is_editorial_or_non_match_title("BRASIL X MÉXICO | ELIMINATÓRIAS DA COPA DO MUNDO DE BASQUETE", allow_individual=False) is False
    assert is_editorial_or_non_match_title("E-STOCK 2026 | 2ª ETAPA", allow_individual=True) is False

    # Bug 2: "ELIMINATÓRIAS DA COPA DO MUNDO DE BASQUETE" DEVE ser BAS, não FUT!
    ev_bas = normalize_event_record({
        "DATA": "30/11/2026", "HORA": "19:30", "EMISSORA": "CazéTV",
        "raw_title": "BRASIL X MÉXICO | ELIMINATÓRIAS DA COPA DO MUNDO DE BASQUETE",
    })
    assert ev_bas["prefix_code"] == "BAS"
    assert ev_bas["TIME CASA"] == "BRASIL"
    assert ev_bas["TIME VISITANTE"] == "MÉXICO"
    assert ev_bas["CAMPEONATO"].startswith("BAS ")

    # Bug 3: Emissoras locais dos EUA bloqueadas; brasileiras aceitas
    for us_rsn in ("MNMT", "DAZN (YES)", "KSBI", "NBCSN", "Thunder App", "Bucks App", "DAZN SAS", "KFAA-TV", "MavsTV", "MyMi"):
        assert is_valid_brazil_broadcaster(us_rsn) is False, f"{us_rsn} deveria ser bloqueada"
    for br_ch in ("ESPN", "ESPN 2", "Disney+", "SporTV", "Premiere", "Globo", "CazéTV", "Prime Video", "BandSports", "NBA League Pass"):
        assert is_valid_brazil_broadcaster(br_ch) is True, f"{br_ch} deveria ser aceita"

    # Bug 4: sportv minúsculo -> SporTV e limpeza de campeonato
    assert normalize_broadcaster("sportv") == "SporTV"
    ev_it = normalize_event_record({
        "DATA": "30/11/2026", "HORA": "15:47", "EMISSORA": "CazéTV",
        "raw_title": "JOGO COMPLETO: CAGLIARI X MILAN | SÉRIE A ITALIANA 26/27 | 13ª RODADA",
    })
    assert ev_it["CAMPEONATO"] == "FUT ITALIANO"
    ev_sub17 = normalize_event_record({
        "DATA": "30/11/2026", "HORA": "09:15", "EMISSORA": "CazéTV",
        "raw_title": "JOGO COMPLETO: BRASIL X MOÇAMBIQUE | COPA DO MUNDO SUB-17 2026 | 16 AVOS DE FINAL",
    })
    assert ev_sub17["CAMPEONATO"] == "FUT MUNDIAL SUB-17"

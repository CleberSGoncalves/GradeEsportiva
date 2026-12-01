# app/excel_exporter.py
"""
Exportador Excel Canônico (openpyxl) no formato exato do Blueprint (Pasta1.xlsx).
Suporta:
  1. Geração de novo arquivo .xlsx com as 6 colunas canônicas exatas.
  2. Append seguro em planilha existente (caminho local/UNC ou upload),
     preservando cabeçalhos, formatação de células, tipagem original,
     criando backup automático e bloqueando 100% de duplicatas.
"""
import io
import shutil
from copy import copy
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Tuple, Optional

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from app.config import CANONICAL_COLUMNS
from app.normalizer import compute_dedup_key
from app.log_manager import get_logger

logger = get_logger("ExcelExporter")


def _extract_canonical_row(ev: Dict[str, Any]) -> List[str]:
    return [
        str(ev.get("event_date") or ev.get("DATA") or "").strip(),
        str(ev.get("broadcaster") or ev.get("EMISSORA") or "").strip(),
        str(ev.get("event_time") or ev.get("HORA") or "").strip(),
        str(ev.get("home_team") or ev.get("TIME CASA") or "").strip(),
        str(ev.get("away_team") or ev.get("TIME VISITANTE") or "").strip(),
        str(ev.get("championship") or ev.get("CAMPEONATO") or "").strip(),
    ]


def build_canonical_workbook_bytes(events: List[Dict[str, Any]], sheet_name: str = "Grade Esportiva") -> bytes:
    """Cria um arquivo Excel .xlsx limpo com exatamente as 6 colunas canônicas do Blueprint."""
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]

    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    cell_font = Font(name="Calibri", size=10, color="111827")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    thin_side = Side(border_style="thin", color="CBD5E1")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ws.append(CANONICAL_COLUMNS)
    for col_idx in range(1, 7):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
    ws.row_dimensions[1].height = 24

    seen_keys = set()
    row_num = 2
    for ev in events:
        row_vals = _extract_canonical_row(ev)
        dkey = compute_dedup_key(row_vals[0], row_vals[2], row_vals[3], row_vals[1])
        if dkey in seen_keys:
            continue
        seen_keys.add(dkey)
        ws.append(row_vals)
        for col_idx in range(1, 7):
            c = ws.cell(row=row_num, column=col_idx)
            c.font = cell_font
            c.border = border
            c.alignment = Alignment(horizontal="center" if col_idx in (1, 3) else "left", vertical="center")
            if row_num % 2 == 1:
                c.fill = zebra_fill
        row_num += 1

    col_widths = [14, 18, 10, 26, 26, 30]
    for idx, width in enumerate(col_widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = width

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:F{max(1, row_num - 1)}"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


def _copy_row_style(ws, src_row: int, dst_row: int, max_col: int = 6) -> None:
    if src_row < 2:
        return
    for col_idx in range(1, max_col + 1):
        src = ws.cell(row=src_row, column=col_idx)
        dst = ws.cell(row=dst_row, column=col_idx)
        if src.has_style:
            dst.font = copy(src.font)
            dst.fill = copy(src.fill)
            dst.border = copy(src.border)
            dst.alignment = copy(src.alignment)
            dst.number_format = src.number_format


def _cell_to_date_str(val: Any) -> str:
    if isinstance(val, datetime):
        return val.strftime("%d/%m/%Y")
    return str(val or "").strip()


def _cell_to_time_str(val: Any) -> str:
    if isinstance(val, datetime):
        return val.strftime("%H:%M")
    if hasattr(val, "strftime"):
        try:
            return val.strftime("%H:%M")
        except Exception:
            pass
    s = str(val or "").strip()
    if len(s) >= 5 and s[2] == ":":
        return s[:5]
    return s


def _append_into_workbook(wb: Workbook, events: List[Dict[str, Any]]) -> Dict[str, Any]:
    ws = wb.active
    # Verifica cabeçalho na linha 1
    first_row = [str(ws.cell(row=1, column=c).value or "").strip().upper() for c in range(1, 7)]
    if not any(first_row):
        ws.append(CANONICAL_COLUMNS)
    else:
        expected = [c.upper() for c in CANONICAL_COLUMNS]
        if first_row != expected:
            logger.warning(f"Cabeçalho da planilha difere levemente do padrão: encontrado={first_row}, esperado={expected}. Mantendo estrutura original.")

    # Coleta chaves existentes para zero duplicações
    existing_keys = set()
    last_data_row = 1
    for r in range(2, ws.max_row + 1):
        d = _cell_to_date_str(ws.cell(row=r, column=1).value)
        em = str(ws.cell(row=r, column=2).value or "").strip()
        hr = _cell_to_time_str(ws.cell(row=r, column=3).value)
        home = str(ws.cell(row=r, column=4).value or "").strip()
        if any((d, em, hr, home)):
            last_data_row = r
            existing_keys.add(compute_dedup_key(d, hr, home, em))

    template_style_row = last_data_row if last_data_row >= 2 else 0
    appended = 0
    duplicates_skipped = 0

    for ev in events:
        row_vals = _extract_canonical_row(ev)
        dkey = compute_dedup_key(row_vals[0], row_vals[2], row_vals[3], row_vals[1])
        if dkey in existing_keys:
            duplicates_skipped += 1
            continue
        existing_keys.add(dkey)
        ws.append(row_vals)
        new_row_idx = ws.max_row
        if template_style_row:
            _copy_row_style(ws, template_style_row, new_row_idx, max_col=6)
        appended += 1

    return {
        "appended": appended,
        "duplicates_skipped": duplicates_skipped,
        "total_rows_after": max(0, ws.max_row - 1),
        "sheet_name": ws.title,
    }


def append_events_to_file(
    file_path: str,
    events: List[Dict[str, Any]],
    create_backup: bool = True,
) -> Dict[str, Any]:
    """
    Anexa eventos diretamente em um arquivo Pasta1.xlsx no disco (ou rede UNC),
    preservando cabeçalhos e formatação, com backup opcional.
    """
    target = Path(file_path)
    backup_path: Optional[str] = None

    if target.exists():
        if create_backup:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            bkp = target.with_name(f"{target.stem}_backup_{ts}{target.suffix}")
            shutil.copy2(target, bkp)
            backup_path = str(bkp)
        wb = load_workbook(str(target))
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        wb = Workbook()

    stats = _append_into_workbook(wb, events)
    wb.save(str(target))
    stats["file_path"] = str(target)
    stats["backup_path"] = backup_path
    logger.info(
        f"Exportação Append concluída em '{target}': +{stats['appended']} novos, {stats['duplicates_skipped']} duplicatas bloqueadas."
    )
    return stats


def append_events_to_bytes(existing_xlsx_bytes: bytes, events: List[Dict[str, Any]]) -> Tuple[bytes, Dict[str, Any]]:
    """Recebe uma planilha enviada via upload, faz append sem duplicatas preservando estilos e retorna os bytes."""
    wb = load_workbook(io.BytesIO(existing_xlsx_bytes))
    stats = _append_into_workbook(wb, events)
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return out.getvalue(), stats


def validate_master_excel_path(file_path: str) -> Dict[str, Any]:
    """Testa acesso de leitura/escrita e estrutura das 6 colunas em um arquivo Pasta1.xlsx."""
    if not file_path or not file_path.strip():
        return {"success": False, "error": "Informe o caminho completo do arquivo .xlsx (ex: C:\\Planilhas\\Pasta1.xlsx)."}
    target = Path(file_path.strip())
    try:
        if target.exists():
            wb = load_workbook(str(target))
            ws = wb.active
            headers = [str(ws.cell(row=1, column=c).value or "").strip() for c in range(1, 7)]
            rows_count = max(0, ws.max_row - 1)
            # Testa permissão de escrita na pasta sem alterar o arquivo
            probe = target.parent / ".grade_write_probe.tmp"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return {
                "success": True,
                "exists": True,
                "sheet_name": ws.title,
                "headers": headers,
                "existing_rows": rows_count,
                "message": f"Arquivo validado com sucesso! Aba '{ws.title}' com {rows_count} registros existentes e escrita liberada.",
            }
        else:
            if not target.parent.exists():
                return {"success": False, "error": f"O diretório '{target.parent}' não existe ou está inacessível."}
            probe = target.parent / ".grade_write_probe.tmp"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return {
                "success": True,
                "exists": False,
                "message": f"Diretório acessível e com permissão de escrita! O arquivo '{target.name}' será criado automaticamente com as 6 colunas canônicas na primeira exportação.",
            }
    except Exception as exc:
        return {"success": False, "error": f"Falha ao validar caminho Excel: {exc}"}

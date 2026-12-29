"""Счета: расчёт, PDF, Excel. Выгрузка отчётов в Excel."""
from __future__ import annotations

import io
from collections import OrderedDict
from datetime import date
from pathlib import Path

from fpdf import FPDF
from fpdf.fonts import FontFace
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import logic
from .db import get_settings

FONTS = Path(__file__).parent / "static" / "fonts"


# ───────────── расчёт ─────────────

def vat_split(amount: float, mode: str, rate: float):
    """Возвращает (НДС, всего к оплате)."""
    if mode == "top":
        vat = round(amount * rate / 100, 2)
        return vat, round(amount + vat, 2)
    if mode == "included":
        return round(amount * rate / (100 + rate), 2), amount
    return 0.0, amount


def build_invoice(conn, project_id: int, period: str) -> dict:
    project = dict(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())
    client = conn.execute("SELECT * FROM clients WHERE id = ?", (project["client_id"],)).fetchone()
    start = date.fromisoformat(period + "-01")
    rows = logic.load_entries(conn, start, logic.month_end(start), project_id=project_id)
    settings = get_settings(conn)

    lines: "OrderedDict[tuple, dict]" = OrderedDict()
    for r in sorted(rows, key=lambda r: (r["user_name"], r["rate"])):
        key = (r["user_name"], r["rate"])
        line = lines.setdefault(key, {"user": r["user_name"], "rate": r["rate"], "hours": 0.0})
        line["hours"] += r["hours"]
    lines_list = []
    for line in lines.values():
        line["hours"] = round(line["hours"], 2)
        line["amount"] = round(line["hours"] * line["rate"], 2)
        lines_list.append(line)

    amount = round(sum(l["amount"] for l in lines_list), 2)
    mode = settings["vat_mode"]
    rate = float(settings["vat_rate"] or 0)
    vat, total = vat_split(amount, mode, rate)
    return {
        "org": {k[4:]: v for k, v in settings.items() if k.startswith("org_")},
        "client": dict(client) if client else {"name": "", "legal_name": ""},
        "project": project["name"],
        "period": period,
        "period_label": logic.month_label(period),
        "service": settings["service_name"] or "Услуги",
        "lines": lines_list,
        "details": [{"day": r["day"], "user": r["user_name"], "direction": r["direction_name"],
                     "hours": r["hours"], "rate": r["rate"], "amount": r["amount"],
                     "note": r["note"]} for r in rows],
        "hours": round(sum(r["hours"] for r in rows), 2),
        "amount": amount,
        "vat_mode": mode,
        "vat_rate": rate,
        "vat": vat,
        "total": total,
    }


def line_title(data: dict, line: dict) -> str:
    return f"{data['service']} по проекту «{data['project']}» за {data['period_label']} — {line['user']}"


def vat_label(data: dict) -> str:
    if data["vat_mode"] == "top":
        return f"НДС {logic.fmt_hours(data['vat_rate'])}%"
    if data["vat_mode"] == "included":
        return f"В том числе НДС {logic.fmt_hours(data['vat_rate'])}%"
    return "Без НДС"


# ───────────── PDF ─────────────

class _PDF(FPDF):
    def __init__(self):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.add_font("PT", "", str(FONTS / "PTSans-Regular.ttf"))
        self.add_font("PT", "B", str(FONTS / "PTSans-Bold.ttf"))
        self.set_auto_page_break(True, margin=15)
        self.set_margins(15, 15, 15)
        self.c_margin = 1.5

    def footer(self):
        self.set_y(-10)
        self.set_font("PT", "", 8)
        self.set_text_color(140)
        self.cell(0, 5, f"Страница {self.page_no()} из {{nb}}", align="R")
        self.set_text_color(0)


def _join(*parts) -> str:
    return ", ".join(p for p in parts if p)


def invoice_pdf(inv: dict) -> bytes:
    data = inv["data"]
    org, cl = data["org"], data["client"]
    pdf = _PDF()
    pdf.alias_nb_pages()
    pdf.add_page()
    w = pdf.epw

    # банковские реквизиты получателя
    pdf.set_font("PT", "", 9)
    pdf.set_draw_color(0)
    x0, y0 = pdf.get_x(), pdf.get_y()
    left, mid = w * 0.58, w * 0.1
    right = w - left - mid
    h = 5
    pdf.multi_cell(left, h, f"{org.get('bank_name') or ' '}\nБанк получателя", border="LTR",
                   new_x="RIGHT", new_y="TOP")
    pdf.cell(mid, h, "БИК", border="LTR")
    pdf.cell(right, h, org.get("bik", ""), border="LTR", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(x0 + left)
    pdf.cell(mid, h, "Сч. №", border="LR")
    pdf.cell(right, h, org.get("corr_account", ""), border="LR", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(left / 2, h, f"ИНН {org.get('inn', '')}", border=1)
    pdf.cell(left / 2, h, f"КПП {org.get('kpp', '')}", border=1)
    pdf.cell(mid, h, "Сч. №", border="LTR")
    pdf.cell(right, h, org.get("account", ""), border="LTR", new_x="LMARGIN", new_y="NEXT")
    pdf.multi_cell(left, h, f"{org.get('name') or ' '}\nПолучатель", border="LRB",
                   new_x="RIGHT", new_y="TOP")
    pdf.cell(mid, h * 2, "", border="LRB")
    pdf.cell(right, h * 2, "", border="LRB", new_x="LMARGIN", new_y="NEXT")

    # заголовок
    pdf.ln(6)
    pdf.set_font("PT", "B", 15)
    pdf.cell(0, 8, f"Счёт на оплату № {inv['number']} от {logic.fmt_date(inv['issued_on'])} г.",
             new_x="LMARGIN", new_y="NEXT")
    pdf.set_line_width(0.5)
    pdf.line(pdf.l_margin, pdf.get_y() + 1, pdf.l_margin + w, pdf.get_y() + 1)
    pdf.set_line_width(0.2)
    pdf.ln(4)

    def party(title, text):
        pdf.set_font("PT", "", 9.5)
        pdf.cell(28, 5, title)
        pdf.set_font("PT", "B", 9.5)
        pdf.multi_cell(w - 28, 5, text, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1.5)

    party("Поставщик:", _join(org.get("name"), org.get("inn") and f"ИНН {org['inn']}",
                              org.get("kpp") and f"КПП {org['kpp']}", org.get("address")))
    party("Покупатель:", _join(cl.get("legal_name") or cl.get("name"),
                               cl.get("inn") and f"ИНН {cl['inn']}",
                               cl.get("kpp") and f"КПП {cl['kpp']}", cl.get("address")))
    if cl.get("contract"):
        party("Основание:", cl["contract"])
    pdf.ln(2)

    # позиции
    pdf.set_font("PT", "", 9)
    head = FontFace(emphasis="BOLD", fill_color=(242, 242, 245))
    with pdf.table(col_widths=(8, 92, 16, 10, 26, 28), text_align=("CENTER", "LEFT", "RIGHT",
                   "CENTER", "RIGHT", "RIGHT"), headings_style=head, line_height=4.8,
                   borders_layout="ALL") as t:
        r = t.row()
        for s in ("№", "Наименование", "Кол-во", "Ед.", "Цена", "Сумма"):
            r.cell(s)
        for i, line in enumerate(data["lines"], 1):
            r = t.row()
            r.cell(str(i))
            r.cell(line_title(data, line))
            r.cell(logic.fmt_hours(line["hours"]))
            r.cell("ч")
            r.cell(logic.fmt_money(line["rate"]))
            r.cell(logic.fmt_money(line["amount"]))

    # итоги
    pdf.ln(2)

    def total_row(label, value, bold=True):
        pdf.set_font("PT", "B" if bold else "", 10)
        pdf.cell(w - 35, 5.5, label, align="R")
        pdf.cell(35, 5.5, value, align="R", new_x="LMARGIN", new_y="NEXT")

    total_row("Итого:", logic.fmt_money(data["amount"]))
    if data["vat_mode"] == "none":
        total_row("Без налога (НДС):", "—")
    else:
        total_row(f"{vat_label(data)}:", logic.fmt_money(data["vat"]))
    total_row("Всего к оплате:", logic.fmt_money(data["total"]))

    pdf.ln(3)
    pdf.set_font("PT", "", 9.5)
    pdf.cell(0, 5, f"Всего наименований {len(data['lines'])}, на сумму "
                   f"{logic.fmt_money(data['total'])} руб.", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("PT", "B", 10)
    pdf.multi_cell(0, 5.5, logic.money_in_words(data["total"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_line_width(0.5)
    pdf.line(pdf.l_margin, pdf.get_y() + 3, pdf.l_margin + w, pdf.get_y() + 3)
    pdf.set_line_width(0.2)
    pdf.ln(12)

    pdf.set_font("PT", "", 10)
    for role, name in (("Руководитель", org.get("director", "")),
                       ("Бухгалтер", org.get("accountant", ""))):
        pdf.cell(32, 6, role)
        y = pdf.get_y() + 5.5
        pdf.line(pdf.get_x(), y, pdf.get_x() + 60, y)
        pdf.cell(64, 6, "")
        pdf.cell(0, 6, name, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(5)

    # приложение: детализация
    pdf.add_page()
    pdf.set_font("PT", "B", 13)
    pdf.cell(0, 7, f"Приложение к счёту № {inv['number']}", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("PT", "", 10)
    pdf.cell(0, 6, f"Детализация работ по проекту «{data['project']}» за {data['period_label']}",
             new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    pdf.set_font("PT", "", 8.5)
    with pdf.table(col_widths=(20, 32, 36, 11, 20, 22, 39),
                   text_align=("LEFT", "LEFT", "LEFT", "RIGHT", "RIGHT", "RIGHT", "LEFT"),
                   headings_style=head, line_height=4.3, borders_layout="HORIZONTAL_LINES") as t:
        r = t.row()
        for s in ("Дата", "Сотрудник", "Направление", "Часы", "Ставка", "Сумма", "Комментарий"):
            r.cell(s)
        for d in data["details"]:
            r = t.row()
            r.cell(logic.fmt_date_short(d["day"]))
            r.cell(d["user"])
            r.cell(d["direction"])
            r.cell(logic.fmt_hours(d["hours"]))
            r.cell(logic.fmt_money(d["rate"]))
            r.cell(logic.fmt_money(d["amount"]))
            r.cell(d["note"] or "")
        r = t.row(style=FontFace(emphasis="BOLD"))
        r.cell("Итого", colspan=3)
        r.cell(logic.fmt_hours(data["hours"]))
        r.cell("")
        r.cell(logic.fmt_money(sum(d["amount"] for d in data["details"])))
        r.cell("")

    return bytes(pdf.output())


# ───────────── Excel ─────────────

_BOLD = Font(bold=True)
_HEAD_FILL = PatternFill("solid", fgColor="F2F2F5")
_THIN = Border(bottom=Side(style="thin", color="D2D2D7"))
_MONEY = '# ##0.00'
_HOURS = '0.##'


def _sheet_table(ws, headers, rows, widths, money_cols=(), hours_cols=(), start_row=1):
    for i, h in enumerate(headers, 1):
        c = ws.cell(start_row, i, h)
        c.font, c.fill, c.border = _BOLD, _HEAD_FILL, _THIN
        ws.column_dimensions[get_column_letter(i)].width = widths[i - 1]
    for r_i, row in enumerate(rows, start_row + 1):
        for c_i, v in enumerate(row, 1):
            c = ws.cell(r_i, c_i, v)
            if c_i in money_cols:
                c.number_format = _MONEY
            elif c_i in hours_cols:
                c.number_format = _HOURS
    ws.freeze_panes = ws.cell(start_row + 1, 1)
    return start_row + len(rows) + 1


def _save(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def invoice_xlsx(inv: dict) -> bytes:
    data = inv["data"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Счёт"
    ws["A1"] = f"Счёт № {inv['number']} от {logic.fmt_date(inv['issued_on'])} г."
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Поставщик: {data['org'].get('name', '')}"
    ws["A3"] = f"Покупатель: {data['client'].get('legal_name') or data['client'].get('name', '')}"
    ws["A4"] = f"Проект: {data['project']}, период: {data['period_label']}"
    rows = [(i, line_title(data, l), l["hours"], "ч", l["rate"], l["amount"])
            for i, l in enumerate(data["lines"], 1)]
    end = _sheet_table(ws, ["№", "Наименование", "Кол-во", "Ед.", "Цена", "Сумма"], rows,
                       [5, 70, 10, 6, 14, 16], money_cols=(5, 6), hours_cols=(3,), start_row=6)
    for label, value in (("Итого", data["amount"]),
                         (vat_label(data), data["vat"] if data["vat_mode"] != "none" else None),
                         ("Всего к оплате", data["total"])):
        ws.cell(end, 5, label).font = _BOLD
        c = ws.cell(end, 6, value)
        c.font, c.number_format = _BOLD, _MONEY
        end += 1
    ws.cell(end + 1, 1, logic.money_in_words(data["total"]))
    for row in ws.iter_rows(min_row=7, min_col=2, max_col=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")

    ws2 = wb.create_sheet("Детализация")
    rows = [(date.fromisoformat(d["day"]), d["user"], d["direction"], d["hours"], d["rate"],
             d["amount"], d["note"]) for d in data["details"]]
    end = _sheet_table(ws2, ["Дата", "Сотрудник", "Направление", "Часы", "Ставка", "Сумма",
                             "Комментарий"], rows, [12, 26, 32, 8, 12, 14, 50],
                       money_cols=(5, 6), hours_cols=(4,))
    for r in ws2.iter_rows(min_row=2, max_col=1):
        r[0].number_format = "DD.MM.YYYY"
    ws2.cell(end, 1, "Итого").font = _BOLD
    ws2.cell(end, 4, data["hours"]).font = _BOLD
    c = ws2.cell(end, 6, round(sum(d["amount"] for d in data["details"]), 2))
    c.font, c.number_format = _BOLD, _MONEY

    ws3 = wb.create_sheet("По сотрудникам")
    _sheet_table(ws3, ["Сотрудник", "Часы", "Ставка", "Сумма"],
                 [(l["user"], l["hours"], l["rate"], l["amount"]) for l in data["lines"]],
                 [30, 10, 14, 16], money_cols=(3, 4), hours_cols=(2,))
    return _save(wb)


def report_xlsx(title: str, items, total, rows: list[dict], group_label: str,
                sub_label: str, with_money: bool) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Сводка"
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14)
    headers = [group_label, sub_label, "Часы", "Оплачиваемые часы"] + (["Сумма"] if with_money else [])
    table = []
    for b in items:
        table.append([b.label + (f" ({b.sub})" if b.sub else ""), "", round(b.hours, 2),
                      round(b.billable_hours, 2)] + ([b.amount] if with_money else []))
        for c in b.children:
            table.append(["", c.label, round(c.hours, 2), round(c.billable_hours, 2)]
                         + ([c.amount] if with_money else []))
    end = _sheet_table(ws, headers, table, [40, 32, 10, 18, 16], money_cols=(5,),
                       hours_cols=(3, 4), start_row=3)
    for r in ws.iter_rows(min_row=4, max_row=end - 1):
        if r[0].value:
            for c in r:
                c.font = _BOLD
    ws.cell(end, 1, "Итого").font = _BOLD
    ws.cell(end, 3, round(total.hours, 2)).font = _BOLD
    ws.cell(end, 4, round(total.billable_hours, 2)).font = _BOLD
    if with_money:
        c = ws.cell(end, 5, total.amount)
        c.font, c.number_format = _BOLD, _MONEY

    ws2 = wb.create_sheet("Подробно")
    headers = ["Дата", "Сотрудник", "Заказчик", "Проект", "Направление", "Часы", "Оплачиваемый"]
    if with_money:
        headers += ["Ставка", "Сумма"]
    headers.append("Комментарий")
    data = []
    for r in rows:
        line = [date.fromisoformat(r["day"]), r["user_name"], r["client_name"], r["project_name"],
                r["direction_name"], r["hours"], "да" if r["billable"] else "нет"]
        if with_money:
            line += [r["rate"], r["amount"]]
        line.append(r["note"])
        data.append(line)
    widths = [12, 24, 26, 30, 28, 8, 13] + ([12, 14] if with_money else []) + [40]
    _sheet_table(ws2, headers, data, widths, money_cols=(8, 9) if with_money else (),
                 hours_cols=(6,))
    for r in ws2.iter_rows(min_row=2, max_col=1):
        r[0].number_format = "DD.MM.YYYY"
    ws2.auto_filter.ref = ws2.dimensions
    return _save(wb)

"""Предметная логика: даты, ставки, закрытые периоды, отчёты."""
from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль",
          "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
              "августа", "сентября", "октября", "ноября", "декабря"]
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
WEEKDAYS_FULL = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]


# ───────────── даты ─────────────

def parse_date(value: str | None, default: date | None = None) -> date:
    try:
        return date.fromisoformat(value) if value else (default or date.today())
    except ValueError:
        return default or date.today()


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def month_key(d: date) -> str:
    return d.strftime("%Y-%m")


def month_start(d: date) -> date:
    return d.replace(day=1)


def add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def month_end(d: date) -> date:
    return add_months(d, 1) - timedelta(days=1)


def month_label(key: str) -> str:
    y, m = key.split("-")
    return f"{MONTHS[int(m) - 1]} {y}"


def fmt_date(d: date | str) -> str:
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return f"{d.day} {MONTHS_GEN[d.month - 1]} {d.year}"


def fmt_date_short(d: date | str) -> str:
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return d.strftime("%d.%m.%Y")


PERIODS = [("month", "Месяц"), ("quarter", "Квартал"), ("half", "Полгода"),
           ("year", "Год"), ("custom", "Период")]


def period_range(kind: str, anchor: date, start: date | None = None, end: date | None = None):
    """Возвращает (начало, конец, подпись, якорь_назад, якорь_вперёд)."""
    if kind == "quarter":
        q = (anchor.month - 1) // 3
        s = date(anchor.year, q * 3 + 1, 1)
        e = month_end(add_months(s, 2))
        label = f"{q + 1}-й квартал {anchor.year}"
        return s, e, label, add_months(s, -3), add_months(s, 3)
    if kind == "half":
        h = (anchor.month - 1) // 6
        s = date(anchor.year, h * 6 + 1, 1)
        e = month_end(add_months(s, 5))
        label = f"{'Первое' if h == 0 else 'Второе'} полугодие {anchor.year}"
        return s, e, label, add_months(s, -6), add_months(s, 6)
    if kind == "year":
        s, e = date(anchor.year, 1, 1), date(anchor.year, 12, 31)
        return s, e, f"{anchor.year} год", date(anchor.year - 1, 1, 1), date(anchor.year + 1, 1, 1)
    if kind == "custom":
        s = start or month_start(anchor)
        e = end or month_end(anchor)
        if e < s:
            s, e = e, s
        return s, e, f"{fmt_date_short(s)} — {fmt_date_short(e)}", None, None
    s = month_start(anchor)
    label = month_label(month_key(s)).capitalize()
    return s, month_end(s), label, add_months(s, -1), add_months(s, 1)


# ───────────── числа ─────────────

def parse_hours(raw) -> float:
    """Понимает «1,5», «1.5», «1:30», «90м», «2ч»."""
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip().lower().replace(",", ".").replace(" ", "")
    if not s:
        return 0.0
    if ":" in s:
        h, m = s.split(":", 1)
        return int(h or 0) + int(m or 0) / 60
    if s.endswith(("м", "мин")):
        return float(s.rstrip("мин")) / 60
    return float(s.rstrip("ч"))


def fmt_hours(h: float | None) -> str:
    if not h:
        return "0"
    s = f"{h:.2f}".rstrip("0").rstrip(".")
    return s.replace(".", ",")


def fmt_money(x: float | None) -> str:
    x = x or 0
    s = f"{x:,.2f}".replace(",", " ").replace(".", ",")
    return s.replace(" ", " ")


# ───────────── сумма прописью ─────────────

_ONES = [["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"],
         ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]]
_TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
          "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят",
         "восемьдесят", "девяносто"]
_HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот",
             "восемьсот", "девятьсот"]
_SCALES = [(("рубль", "рубля", "рублей"), 0), (("тысяча", "тысячи", "тысяч"), 1),
           (("миллион", "миллиона", "миллионов"), 0), (("миллиард", "миллиарда", "миллиардов"), 0)]


def plural(n: int, forms) -> str:
    n = abs(n) % 100
    if 10 < n < 20:
        return forms[2]
    n %= 10
    return forms[0] if n == 1 else forms[1] if 2 <= n <= 4 else forms[2]


def _triad(n: int, fem: int) -> list[str]:
    words = [_HUNDREDS[n // 100]]
    rest = n % 100
    if 10 <= rest < 20:
        words.append(_TEENS[rest - 10])
    else:
        words += [_TENS[rest // 10], _ONES[fem][rest % 10]]
    return [w for w in words if w]


def money_in_words(amount: float) -> str:
    total_kop = round(amount * 100)
    rub, kop = divmod(total_kop, 100)
    parts: list[str] = []
    if rub == 0:
        parts = ["ноль", "рублей"]
    else:
        n, i = rub, 0
        chunks = []
        while n:
            n, t = divmod(n, 1000)
            forms, fem = _SCALES[i]
            if t or i == 0:
                words = _triad(t, fem)
                if i == 0:
                    words.append(plural(t, forms))
                elif t:
                    words.append(plural(t, forms))
                chunks.append(words)
            i += 1
        for c in reversed(chunks):
            parts += c
    text = " ".join(parts)
    return f"{text[:1].upper()}{text[1:]} {kop:02d} {plural(kop, ('копейка', 'копейки', 'копеек'))}"


# ───────────── ставки ─────────────

class RateBook:
    """Все ставки в памяти; поиск ставки на дату за O(log n)."""

    def __init__(self, conn):
        self._data: dict[tuple, tuple[list[str], list[float]]] = {}
        rows = conn.execute("SELECT user_id, project_id, rate, valid_from FROM rates "
                            "ORDER BY valid_from, id").fetchall()
        tmp: dict[tuple, list] = defaultdict(list)
        for r in rows:
            tmp[(r["user_id"], r["project_id"])].append((r["valid_from"], r["rate"]))
        for k, items in tmp.items():
            # при нескольких записях на одну дату побеждает последняя
            dedup = {}
            for d, rate in items:
                dedup[d] = rate
            days = sorted(dedup)
            self._data[k] = (days, [dedup[d] for d in days])

    def _lookup(self, key, day: str):
        if key not in self._data:
            return None
        days, rates = self._data[key]
        i = bisect.bisect_right(days, day) - 1
        return rates[i] if i >= 0 else None

    def rate(self, user_id: int, project_id: int, day: str) -> float:
        r = self._lookup((user_id, project_id), day)
        if r is None:
            r = self._lookup((user_id, None), day)
        return r or 0.0


def current_rate(conn, user_id: int, project_id: int | None):
    """Ставка, действующая сегодня (без подстановки базовой)."""
    row = conn.execute(
        "SELECT rate, valid_from FROM rates WHERE user_id = ? AND project_id IS ? "
        "AND valid_from <= ? ORDER BY valid_from DESC, id DESC LIMIT 1",
        (user_id, project_id, date.today().isoformat())).fetchone()
    return row


# ───────────── закрытые периоды ─────────────

class Locks:
    """Месяц закрыт целиком, либо по проекту выставлен счёт за месяц."""

    def __init__(self, conn):
        self.months = {r[0] for r in conn.execute("SELECT month FROM closed_months")}
        self.invoiced = {(r[0], r[1]) for r in conn.execute(
            "SELECT project_id, period FROM invoices WHERE status = 'issued'")}

    def locked(self, project_id: int, day: str) -> bool:
        m = day[:7]
        return m in self.months or (project_id, m) in self.invoiced

    def month_closed(self, day: str) -> bool:
        return day[:7] in self.months


# ───────────── отчёты ─────────────

@dataclass
class Bucket:
    key: object
    label: str
    sub: str = ""
    hours: float = 0
    billable_hours: float = 0
    amount: float = 0
    children: dict = field(default_factory=dict)

    def add(self, hours, billable, amount):
        self.hours += hours
        if billable:
            self.billable_hours += hours
            self.amount += amount


GROUPS = [("project", "Проекты"), ("client", "Заказчики"), ("user", "Сотрудники"),
          ("direction", "Направления")]


def load_entries(conn, start: date, end: date, *, user_id=None, project_id=None, client_id=None):
    sql = """
        SELECT e.id, e.day, e.hours, e.note, e.user_id, e.project_id, e.direction_id,
               u.name AS user_name, p.name AS project_name, p.billable,
               d.name AS direction_name, p.client_id, COALESCE(c.name, 'Без заказчика') AS client_name
        FROM entries e
        JOIN users u ON u.id = e.user_id
        JOIN projects p ON p.id = e.project_id
        JOIN directions d ON d.id = e.direction_id
        LEFT JOIN clients c ON c.id = p.client_id
        WHERE e.day BETWEEN ? AND ?"""
    args: list = [start.isoformat(), end.isoformat()]
    if user_id:
        sql += " AND e.user_id = ?"
        args.append(user_id)
    if project_id:
        sql += " AND e.project_id = ?"
        args.append(project_id)
    if client_id:
        sql += " AND p.client_id = ?"
        args.append(client_id)
    sql += " ORDER BY e.day, u.name, p.name, d.name"
    rows = [dict(r) for r in conn.execute(sql, args)]
    book = RateBook(conn)
    for r in rows:
        r["rate"] = book.rate(r["user_id"], r["project_id"], r["day"]) if r["billable"] else 0.0
        r["amount"] = round(r["hours"] * r["rate"], 2)
    return rows


def _keys(group: str, r: dict):
    if group == "client":
        return (r["client_id"], r["client_name"], ""), (r["project_id"], r["project_name"], "")
    if group == "user":
        return (r["user_id"], r["user_name"], ""), (r["project_id"], r["project_name"], "")
    if group == "direction":
        return ((r["direction_id"], r["direction_name"], r["project_name"]),
                (r["user_id"], r["user_name"], ""))
    return (r["project_id"], r["project_name"], r["client_name"]), (r["user_id"], r["user_name"], "")


def build_report(rows: list[dict], group: str):
    top: dict = {}
    total = Bucket(None, "Итого")
    for r in rows:
        (k1, l1, s1), (k2, l2, s2) = _keys(group, r)
        b = top.setdefault(k1, Bucket(k1, l1, s1))
        c = b.children.setdefault(k2, Bucket(k2, l2, s2))
        for x in (b, c, total):
            x.add(r["hours"], r["billable"], r["amount"])
    items = sorted(top.values(), key=lambda b: -b.hours)
    for b in items:
        b.children = sorted(b.children.values(), key=lambda c: -c.hours)
    return items, total

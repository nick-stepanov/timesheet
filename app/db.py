"""Хранилище: SQLite, простые SQL-запросы без ORM."""
import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("TABEL_DB", BASE_DIR / "data" / "tabel.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    login         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name          TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin', 'accountant', 'employee')),
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS clients (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    legal_name   TEXT NOT NULL DEFAULT '',
    inn          TEXT NOT NULL DEFAULT '',
    kpp          TEXT NOT NULL DEFAULT '',
    ogrn         TEXT NOT NULL DEFAULT '',
    address      TEXT NOT NULL DEFAULT '',
    bank_name    TEXT NOT NULL DEFAULT '',
    bik          TEXT NOT NULL DEFAULT '',
    account      TEXT NOT NULL DEFAULT '',
    corr_account TEXT NOT NULL DEFAULT '',
    contract     TEXT NOT NULL DEFAULT '',
    email        TEXT NOT NULL DEFAULT '',
    phone        TEXT NOT NULL DEFAULT '',
    archived     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS projects (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    client_id INTEGER REFERENCES clients(id),
    billable  INTEGER NOT NULL DEFAULT 1,
    archived  INTEGER NOT NULL DEFAULT 0,
    note      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS directions (
    id         INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    name       TEXT NOT NULL,
    archived   INTEGER NOT NULL DEFAULT 0
);

-- Ставки. project_id IS NULL — базовая ставка сотрудника.
-- Действует с valid_from до следующей записи — прошлые месяцы считаются по старой ставке.
CREATE TABLE IF NOT EXISTS rates (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    project_id INTEGER REFERENCES projects(id),
    rate       REAL NOT NULL,
    valid_from TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entries (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    project_id   INTEGER NOT NULL REFERENCES projects(id),
    direction_id INTEGER NOT NULL REFERENCES directions(id),
    day          TEXT NOT NULL,
    hours        REAL NOT NULL,
    note         TEXT NOT NULL DEFAULT '',
    UNIQUE (user_id, direction_id, day)
);
CREATE INDEX IF NOT EXISTS entries_day ON entries(day);
CREATE INDEX IF NOT EXISTS entries_project_day ON entries(project_id, day);

CREATE TABLE IF NOT EXISTS templates (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    name       TEXT NOT NULL,
    with_hours INTEGER NOT NULL DEFAULT 0,
    with_notes INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS template_rows (
    id           INTEGER PRIMARY KEY,
    template_id  INTEGER NOT NULL REFERENCES templates(id) ON DELETE CASCADE,
    direction_id INTEGER NOT NULL REFERENCES directions(id),
    hours        TEXT NOT NULL DEFAULT '[]',   -- JSON: 7 значений пн..вс
    notes        TEXT NOT NULL DEFAULT '[]'    -- JSON: 7 комментариев пн..вс
);

CREATE TABLE IF NOT EXISTS closed_months (
    month     TEXT PRIMARY KEY,               -- 'ГГГГ-ММ'
    closed_at TEXT NOT NULL DEFAULT (datetime('now')),
    closed_by INTEGER REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS invoices (
    id         INTEGER PRIMARY KEY,
    number     TEXT NOT NULL,
    year       INTEGER NOT NULL,
    seq        INTEGER NOT NULL,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    period     TEXT NOT NULL,                 -- 'ГГГГ-ММ'
    issued_on  TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id),
    status     TEXT NOT NULL DEFAULT 'issued' CHECK (status IN ('issued', 'cancelled')),
    hours      REAL NOT NULL,
    amount     REAL NOT NULL,
    vat        REAL NOT NULL DEFAULT 0,
    total      REAL NOT NULL,
    data       TEXT NOT NULL                  -- JSON-снимок: реквизиты, строки, детализация
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

-- идущий счётчик: не больше одного на сотрудника
CREATE TABLE IF NOT EXISTS timers (
    user_id      INTEGER PRIMARY KEY REFERENCES users(id),
    direction_id INTEGER NOT NULL REFERENCES directions(id),
    started_at   TEXT NOT NULL
);

-- плитки на странице «Мой день»
CREATE TABLE IF NOT EXISTS tiles (
    user_id      INTEGER NOT NULL REFERENCES users(id),
    direction_id INTEGER NOT NULL REFERENCES directions(id),
    pos          INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, direction_id)
);

-- одноразовые ссылки: приглашение и сброс пароля (храним только хэш)
CREATE TABLE IF NOT EXISTS password_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    expires_at TEXT NOT NULL,
    used       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS feedback (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    page       TEXT NOT NULL DEFAULT '',
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    done       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS external_ids (
    source   TEXT NOT NULL,
    kind     TEXT NOT NULL,
    ext_id   TEXT NOT NULL,
    local_id INTEGER NOT NULL,
    PRIMARY KEY (source, kind, ext_id)
);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)  # одно соединение на запрос
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


MIGRATIONS = [
    "ALTER TABLE users ADD COLUMN last_login TEXT",
]


def init() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        for sql in MIGRATIONS:
            try:
                conn.execute(sql)
            except sqlite3.OperationalError:
                pass   # уже применено


def get_db():
    """Зависимость FastAPI: соединение на запрос, фиксация в конце."""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SETTINGS_DEFAULTS = {
    "org_name": "",
    "org_inn": "",
    "org_kpp": "",
    "org_ogrn": "",
    "org_address": "",
    "org_bank_name": "",
    "org_bik": "",
    "org_account": "",
    "org_corr_account": "",
    "org_director": "",
    "org_accountant": "",
    "vat_mode": "none",        # none — без НДС; top — сверху; included — в том числе
    "vat_rate": "22",
    "service_name": "Консультационные услуги",
    "invoice_prefix": "",
    "site_url": "",            # адрес сайта для ссылок в письмах
    "smtp_host": "",
    "smtp_port": "465",
    "smtp_user": "",
    "smtp_password": "",
    "smtp_from": "",
}


def get_settings(conn) -> dict:
    data = dict(SETTINGS_DEFAULTS)
    for row in conn.execute("SELECT key, value FROM settings"):
        data[row["key"]] = row["value"]
    return data


def save_settings(conn, values: dict) -> None:
    for key, value in values.items():
        if key == "smtp_password" and not value.strip():
            continue   # пустое поле — оставить сохранённый пароль
        if key in SETTINGS_DEFAULTS:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value.strip()),
            )

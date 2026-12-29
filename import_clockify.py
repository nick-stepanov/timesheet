"""Перенос данных из Clockify.

    CLOCKIFY_API_KEY=... uv run python import_clockify.py            # справочники
    CLOCKIFY_API_KEY=... uv run python import_clockify.py --history  # + все часы

Повторный запуск безопасен: уже перенесённое обновляется, а не дублируется.
Пароли новых сотрудников сохраняются в data/пароли.txt.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx

from app import db as dbm
from app.security import hash_password

API = "https://api.clockify.me/api/v1"


class Clockify:
    def __init__(self, key: str):
        self.http = httpx.Client(headers={"X-Api-Key": key}, timeout=60)

    def get(self, path, **params):
        for attempt in range(8):
            r = self.http.get(API + path, params=params)
            if r.status_code != 429:
                break
            if "per hour" in r.text:
                sys.exit("Clockify: исчерпан лимит запросов бесплатного тарифа (30 в час). "
                         "Подождите час и запустите снова — уже перенесённое не задвоится.")
            time.sleep(1 + attempt)
        r.raise_for_status()
        return r.json()

    def pages(self, path, **params):
        page = 1
        while True:
            items = self.get(path, page=page, **{"page-size": 1000}, **params)
            yield from items
            if len(items) < 1000:
                return
            page += 1


def mapped(conn, kind, ext_id):
    r = conn.execute("SELECT local_id FROM external_ids WHERE source='clockify' AND kind=? AND ext_id=?",
                     (kind, ext_id)).fetchone()
    return r[0] if r else None


def remember(conn, kind, ext_id, local_id):
    conn.execute("INSERT OR REPLACE INTO external_ids(source, kind, ext_id, local_id) VALUES ('clockify', ?, ?, ?)",
                 (kind, ext_id, local_id))


def rate_value(obj):
    hr = (obj or {}).get("hourlyRate") or {}
    amount = hr.get("amount")
    return amount / 100 if amount else None   # Clockify хранит в копейках


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", action="store_true", help="перенести также все записи времени")
    ap.add_argument("--since", default="2020-01-01", help="с какой даты переносить часы")
    ap.add_argument("--again", action="store_true", help="перенести часы заново, даже у уже перенесённых")
    args = ap.parse_args()
    key = os.environ.get("CLOCKIFY_API_KEY")
    if not key:
        sys.exit("Укажите ключ: CLOCKIFY_API_KEY=... uv run python import_clockify.py")

    cf = Clockify(key)
    dbm.init()
    conn = dbm.connect()
    ws = cf.get("/workspaces")[0]
    W = f"/workspaces/{ws['id']}"
    print(f"Пространство: {ws['name']}")

    # заказчики
    for c in cf.pages(f"{W}/clients"):
        cid = mapped(conn, "client", c["id"])
        if cid:
            conn.execute("UPDATE clients SET name=?, archived=? WHERE id=?", (c["name"], int(c["archived"]), cid))
        else:
            cid = conn.execute("INSERT INTO clients(name, address, email, archived) VALUES (?, ?, ?, ?)",
                               (c["name"], c.get("address") or "", c.get("email") or "",
                                int(c["archived"]))).lastrowid
            remember(conn, "client", c["id"], cid)
    print("Заказчики перенесены")

    # сотрудники
    passwords = []
    users = list(cf.pages(f"{W}/users", memberships="WORKSPACE"))
    tz_of = {}
    for u in users:
        tz_of[u["id"]] = (u.get("settings") or {}).get("timeZone") or "Europe/Moscow"
        uid = mapped(conn, "user", u["id"])
        email = (u.get("email") or "").lower()
        login = email or u["name"]
        if not uid:
            row = conn.execute("SELECT id FROM users WHERE login IN (?, ?) OR name = ?",
                               (login, login.split("@")[0], u["name"])).fetchone()
            if row:
                uid = row[0]
            else:
                pw = secrets.token_urlsafe(8)
                uid = conn.execute("INSERT INTO users(login, name, password_hash, role, active) VALUES (?, ?, ?, 'employee', ?)",
                                   (login, u["name"], hash_password(pw), int(u["status"] == "ACTIVE"))).lastrowid
                passwords.append(f"{u['name']}\t{login}\t{pw}")
            remember(conn, "user", u["id"], uid)
        for m in u.get("memberships") or []:
            r = rate_value(m)
            if r and not conn.execute("SELECT 1 FROM rates WHERE user_id=? AND project_id IS NULL", (uid,)).fetchone():
                conn.execute("INSERT INTO rates(user_id, project_id, rate, valid_from) VALUES (?, NULL, ?, '2000-01-01')", (uid, r))
    print(f"Сотрудники: {len(users)}, новых: {len(passwords)}")

    # проекты и направления
    general = {}
    projects = list(cf.pages(f"{W}/projects", hydrated="true"))  # сразу с направлениями
    for p in projects:
        pid = mapped(conn, "project", p["id"])
        client = mapped(conn, "client", p["clientId"]) if p.get("clientId") else None
        if pid:
            conn.execute("UPDATE projects SET name=?, client_id=?, billable=?, archived=? WHERE id=?",
                         (p["name"], client, int(p["billable"]), int(p["archived"]), pid))
        else:
            pid = conn.execute("INSERT INTO projects(name, client_id, billable, archived) VALUES (?, ?, ?, ?)",
                               (p["name"], client, int(p["billable"]), int(p["archived"]))).lastrowid
            remember(conn, "project", p["id"], pid)
        for t in p.get("tasks") or []:
            did = mapped(conn, "task", t["id"])
            archived = int(t.get("status") == "DONE")
            if did:
                conn.execute("UPDATE directions SET name=?, archived=? WHERE id=?", (t["name"], archived, did))
            else:
                did = conn.execute("INSERT INTO directions(project_id, name, archived) VALUES (?, ?, ?)",
                                   (pid, t["name"], archived)).lastrowid
                remember(conn, "task", t["id"], did)
        row = conn.execute("SELECT id FROM directions WHERE project_id=? AND name='Общее'", (pid,)).fetchone()
        has_dirs = conn.execute("SELECT 1 FROM directions WHERE project_id=?", (pid,)).fetchone()
        if row:
            general[p["id"]] = row[0]
        elif not has_dirs:
            general[p["id"]] = conn.execute("INSERT INTO directions(project_id, name) VALUES (?, 'Общее')", (pid,)).lastrowid
        for m in p.get("memberships") or []:
            r = rate_value(m)
            uid = mapped(conn, "user", m["userId"])
            if r and uid and not conn.execute("SELECT 1 FROM rates WHERE user_id=? AND project_id=?", (uid, pid)).fetchone():
                conn.execute("INSERT INTO rates(user_id, project_id, rate, valid_from) VALUES (?, ?, ?, '2000-01-01')", (uid, pid, r))
    print(f"Проекты: {len(projects)}")
    conn.commit()

    if passwords:
        path = dbm.BASE_DIR / "data" / "пароли.txt"
        with open(path, "a") as f:
            f.write("\n".join(passwords) + "\n")
        path.chmod(0o600)
        print(f"Пароли новых сотрудников: {path}")

    if not args.history:
        print("Готово. Чтобы перенести часы, запустите с --history")
        return

    # записи времени: суммируем по сотрудник × направление × день
    since = f"{args.since}T00:00:00Z"
    total, skipped = 0, 0
    for u in users:
        uid = mapped(conn, "user", u["id"])
        if mapped(conn, "history_done", u["id"]) and not args.again:
            print(f"  {u['name']}: уже перенесено ранее")
            continue
        tz = ZoneInfo(tz_of[u["id"]])
        agg = defaultdict(lambda: [0.0, []])
        for e in cf.pages(f"{W}/user/{u['id']}/time-entries", start=since):
            iv = e["timeInterval"]
            if not e.get("projectId") or not iv.get("end"):
                skipped += 1
                continue
            s = datetime.fromisoformat(iv["start"].replace("Z", "+00:00"))
            en = datetime.fromisoformat(iv["end"].replace("Z", "+00:00"))
            did = mapped(conn, "task", e["taskId"]) if e.get("taskId") else None
            if not did:
                did = general.get(e["projectId"])
                if not did:
                    pid = mapped(conn, "project", e["projectId"])
                    if not pid:
                        skipped += 1
                        continue
                    did = conn.execute("INSERT INTO directions(project_id, name) VALUES (?, 'Общее')", (pid,)).lastrowid
                    general[e["projectId"]] = did
            a = agg[(did, s.astimezone(tz).date().isoformat())]
            a[0] += (en - s).total_seconds() / 3600
            if e.get("description") and e["description"] not in a[1]:
                a[1].append(e["description"])
        for (did, day), (hours, notes) in agg.items():
            pid = conn.execute("SELECT project_id FROM directions WHERE id=?", (did,)).fetchone()[0]
            conn.execute("""INSERT INTO entries(user_id, project_id, direction_id, day, hours, note)
                            VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, direction_id, day)
                            DO UPDATE SET hours=excluded.hours, note=excluded.note""",
                         (uid, pid, did, day, round(hours, 2), "; ".join(notes)[:500]))
            total += 1
        remember(conn, "history_done", u["id"], uid)   # при повторном запуске не качаем снова
        conn.commit()
        print(f"  {u['name']}: {len(agg)} записей")
    print(f"Часы перенесены: {total} записей (пропущено без проекта или незавершённых: {skipped})")


if __name__ == "__main__":
    main()

"""Табель учёта рабочего времени."""
from __future__ import annotations

import json
import os
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import db as dbm
from . import invoices as inv
from . import logic
from . import mailer
from .db import get_db
from .security import (ROLES, LoginRequired, can_see_all, check_password, current_user,
                       hash_password, is_admin, require_admin, require_viewer, secret_key)

HERE = Path(__file__).parent
app = FastAPI(title="Табель", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=secret_key(), same_site="lax",
                   max_age=60 * 60 * 24 * 30, session_cookie="tabel",
                   https_only=os.environ.get("TABEL_HTTPS") == "1")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(
    fmt_hours=logic.fmt_hours, fmt_money=logic.fmt_money, fmt_date=logic.fmt_date,
    fmt_date_short=logic.fmt_date_short, month_label=logic.month_label, ROLES=ROLES,
)
dbm.init()


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, exc):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": "Требуется вход"}, status_code=401)
    if not _has_users():
        return RedirectResponse("/setup", 303)
    return RedirectResponse(f"/login?next={quote(str(request.url.path))}", 303)


def _has_users() -> bool:
    with dbm.connect() as c:
        return c.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def flash(request: Request, text: str, kind: str = "ok", link: str = ""):
    request.session.setdefault("flash", []).append({"text": text, "kind": kind, "link": link})


def norm_email(value: str) -> str:
    return value.strip().lower()


def _send_link(request, db, person: dict, invite: bool):
    """Отправить ссылку на пароль и сообщить руководителю, что получилось."""
    link, sent, error = mailer.password_link(db, request, person, invite)
    what = "Приглашение" if invite else "Ссылка для смены пароля"
    if sent:
        flash(request, f"{what} отправлено на {person['login']}")
    else:
        flash(request, f"Письмо не отправлено ({error}). Перешлите ссылку {person['name']} сами:",
              "warn", link)


def render(request: Request, name: str, user=None, **ctx):
    messages = request.session.pop("flash", [])
    running = None
    new_feedback = 0
    if user:
        with dbm.connect() as c:
            if is_admin(user):
                new_feedback = c.execute("SELECT COUNT(*) FROM feedback WHERE done = 0").fetchone()[0]
            r = c.execute("""SELECT t.started_at, d.name FROM timers t JOIN directions d
                             ON d.id = t.direction_id WHERE t.user_id = ?""", (user["id"],)).fetchone()
            if r:
                running = {"name": r["name"], "elapsed": int((_now() - datetime.fromisoformat(
                    r["started_at"])).total_seconds())}
    return templates.TemplateResponse(request, name, {
        "user": user, "messages": messages, "admin": bool(user and is_admin(user)),
        "viewer": bool(user and can_see_all(user)), "path": request.url.path,
        "running": running, "new_feedback": new_feedback, **ctx})


def back(url: str):
    return RedirectResponse(url, 303)


# ───────────── вход ─────────────

@app.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    if _has_users():
        return back("/login")
    return render(request, "setup.html")


@app.post("/setup")
def setup(request: Request, name: str = Form(...), login: str = Form(...),  # login — почта
          password: str = Form(...), db=Depends(get_db)):
    if db.execute("SELECT 1 FROM users").fetchone():
        return back("/login")
    if len(password) < 8:
        flash(request, "Пароль должен быть не короче 8 символов", "error")
        return back("/setup")
    cur = db.execute("INSERT INTO users(login, name, password_hash, role) VALUES (?, ?, ?, 'admin')",
                     (norm_email(login), name.strip(), hash_password(password)))
    request.session["uid"] = cur.lastrowid
    return back("/settings")


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    return render(request, "login.html", next=next)


@app.post("/login")
def login(request: Request, login: str = Form(...), password: str = Form(...),
          next: str = Form("/"), db=Depends(get_db)):
    user = db.execute("SELECT * FROM users WHERE login = ? AND active = 1", (login.strip(),)).fetchone()
    if not user or not check_password(password, user["password_hash"]):
        flash(request, "Неверная почта или пароль", "error")
        return back(f"/login?next={quote(next)}")
    request.session.clear()
    request.session["uid"] = user["id"]
    db.execute("UPDATE users SET last_login = datetime('now') WHERE id = ?", (user["id"],))
    return back(next if next.startswith("/") and not next.startswith("//") else "/")


@app.get("/forgot", response_class=HTMLResponse)
def forgot_page(request: Request):
    return render(request, "forgot.html")


@app.post("/forgot")
def forgot(request: Request, email: str = Form(...), db=Depends(get_db)):
    person = db.execute("SELECT * FROM users WHERE login = ? AND active = 1", (norm_email(email),)).fetchone()
    if person:
        mailer.password_link(db, request, dict(person), invite=False)
    # одинаковый ответ, чтобы нельзя было подбирать чужие адреса
    return render(request, "forgot.html", sent=True, email=norm_email(email))


@app.get("/password/{token}", response_class=HTMLResponse)
def password_page(request: Request, token: str, db=Depends(get_db)):
    row = mailer.check_token(db, token)
    person = db.execute("SELECT name, login FROM users WHERE id = ?", (row["user_id"],)).fetchone() if row else None
    return render(request, "password.html", token=token, person=person)


@app.post("/password/{token}")
def password_set(request: Request, token: str, password: str = Form(...), db=Depends(get_db)):
    row = mailer.check_token(db, token)
    if not row:
        return back(f"/password/{token}")
    if len(password) < 8:
        flash(request, "Пароль должен быть не короче 8 символов", "error")
        return back(f"/password/{token}")
    db.execute("UPDATE users SET password_hash = ?, last_login = datetime('now') WHERE id = ?",
               (hash_password(password), row["user_id"]))
    mailer.use_token(db, token)
    request.session.clear()
    request.session["uid"] = row["user_id"]
    return back("/")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return back("/login")


@app.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request, user=Depends(current_user)):
    return render(request, "profile.html", user)


@app.post("/profile")
def profile(request: Request, old: str = Form(...), new: str = Form(...),
            user=Depends(current_user), db=Depends(get_db)):
    if not check_password(old, user["password_hash"]):
        flash(request, "Текущий пароль указан неверно", "error")
    elif len(new) < 8:
        flash(request, "Новый пароль должен быть не короче 8 символов", "error")
    else:
        db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new), user["id"]))
        flash(request, "Пароль изменён")
    return back("/profile")


@app.get("/")
def home(user=Depends(current_user)):
    return back("/day")


# ───────────── табель ─────────────

def _catalog(db):
    rows = db.execute("""
        SELECT p.id AS pid, p.name AS project, p.billable, COALESCE(c.name, '') AS client,
               d.id AS did, d.name AS direction
        FROM projects p JOIN directions d ON d.project_id = p.id
        LEFT JOIN clients c ON c.id = p.client_id
        WHERE p.archived = 0 AND d.archived = 0
        ORDER BY p.name COLLATE NOCASE, d.name COLLATE NOCASE""").fetchall()
    out: dict[int, dict] = {}
    for r in rows:
        p = out.setdefault(r["pid"], {"id": r["pid"], "name": r["project"], "client": r["client"],
                                      "billable": bool(r["billable"]), "directions": []})
        p["directions"].append({"id": r["did"], "name": r["direction"]})
    return list(out.values())


def _target_user(db, user, user_id: int | None):
    if user_id and user_id != user["id"]:
        if not can_see_all(user):
            raise HTTPException(403, "Недостаточно прав")
        target = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not target:
            raise HTTPException(404, "Сотрудник не найден")
        return dict(target)
    return user


@app.get("/tabel", response_class=HTMLResponse)
def tabel(request: Request, week: str | None = None, user_id: int | None = None,
          user=Depends(current_user), db=Depends(get_db)):
    target = _target_user(db, user, user_id)
    start = logic.monday(logic.parse_date(week))
    days = [start + timedelta(days=i) for i in range(7)]
    iso = [d.isoformat() for d in days]
    editable = target["id"] == user["id"] or is_admin(user)

    entries = db.execute("""
        SELECT e.*, p.name AS project, d.name AS direction, COALESCE(c.name, '') AS client,
               p.billable
        FROM entries e JOIN projects p ON p.id = e.project_id
        JOIN directions d ON d.id = e.direction_id LEFT JOIN clients c ON c.id = p.client_id
        WHERE e.user_id = ? AND e.day BETWEEN ? AND ?""", (target["id"], iso[0], iso[-1])).fetchall()
    rows: dict[int, dict] = {}
    for e in entries:
        r = rows.setdefault(e["direction_id"], {
            "direction_id": e["direction_id"], "project_id": e["project_id"],
            "project": e["project"], "direction": e["direction"], "client": e["client"],
            "billable": bool(e["billable"]), "cells": {}})
        r["cells"][e["day"]] = {"h": e["hours"], "n": e["note"]}
    rows_list = sorted(rows.values(), key=lambda r: (r["project"].lower(), r["direction"].lower()))

    locks = logic.Locks(db)
    closed_days = [d for d in iso if locks.month_closed(d)]
    invoiced: dict[int, list[str]] = {}
    for pid, month in locks.invoiced:
        hit = [d for d in iso if d[:7] == month]
        if hit:
            invoiced.setdefault(pid, []).extend(hit)

    prev = db.execute("""SELECT DISTINCT e.direction_id FROM entries e
        JOIN directions d ON d.id = e.direction_id JOIN projects p ON p.id = e.project_id
        WHERE e.user_id = ? AND e.day BETWEEN ? AND ? AND d.archived = 0 AND p.archived = 0""",
                      (target["id"], (start - timedelta(days=7)).isoformat(),
                       (start - timedelta(days=1)).isoformat())).fetchall()

    tpls = []
    for t in db.execute("SELECT * FROM templates WHERE user_id = ? ORDER BY name COLLATE NOCASE",
                        (target["id"],)):
        trows = db.execute("SELECT direction_id, hours, notes FROM template_rows WHERE template_id = ?",
                           (t["id"],)).fetchall()
        tpls.append({"id": t["id"], "name": t["name"], "with_hours": bool(t["with_hours"]),
                     "with_notes": bool(t["with_notes"]),
                     "rows": [{"direction_id": r["direction_id"], "hours": json.loads(r["hours"]),
                               "notes": json.loads(r["notes"])} for r in trows]})

    people = db.execute("SELECT id, name FROM users WHERE active = 1 ORDER BY name").fetchall() \
        if can_see_all(user) else []
    today = date.today()
    data = {
        "userId": target["id"], "editable": editable,
        "days": [{"iso": d.isoformat(), "dow": logic.WEEKDAYS[i], "num": d.day,
                  "today": d == today, "weekend": i >= 5} for i, d in enumerate(days)],
        "rows": rows_list, "catalog": _catalog(db), "closedDays": closed_days,
        "invoiced": invoiced, "prevRows": [r[0] for r in prev], "templates": tpls,
    }
    week_label = (f"{days[0].day} {logic.MONTHS_GEN[days[0].month - 1]} — "
                  f"{days[-1].day} {logic.MONTHS_GEN[days[-1].month - 1]} {days[-1].year}")
    return render(request, "tabel.html", user, target=target, data=data, week_label=week_label,
                  prev_week=(start - timedelta(days=7)).isoformat(),
                  next_week=(start + timedelta(days=7)).isoformat(),
                  this_week=logic.monday(today).isoformat(), is_current=start == logic.monday(today),
                  people=people)


def _check_edit(db, user, user_id: int):
    if user_id != user["id"] and not is_admin(user):
        raise HTTPException(403, "Можно менять только свой табель")


@app.post("/api/entry")
async def api_entry(request: Request, user=Depends(current_user), db=Depends(get_db)):
    body = await request.json()
    uid = int(body.get("user_id") or user["id"])
    _check_edit(db, user, uid)
    did = int(body["direction_id"])
    day = logic.parse_date(body["day"]).isoformat()
    try:
        hours = round(logic.parse_hours(body.get("hours")), 2)
    except ValueError:
        return JSONResponse({"error": "Не понимаю, сколько часов"}, 400)
    if not 0 <= hours <= 24:
        return JSONResponse({"error": "От 0 до 24 часов в день"}, 400)
    note = (body.get("note") or "").strip()[:500]
    d = db.execute("SELECT d.*, p.archived AS p_archived FROM directions d "
                   "JOIN projects p ON p.id = d.project_id WHERE d.id = ?", (did,)).fetchone()
    if not d:
        return JSONResponse({"error": "Направление не найдено"}, 404)
    if logic.Locks(db).locked(d["project_id"], day):
        return JSONResponse({"error": "Период закрыт — изменения невозможны"}, 409)
    existing = db.execute("SELECT id FROM entries WHERE user_id = ? AND direction_id = ? AND day = ?",
                          (uid, did, day)).fetchone()
    if not existing and (d["archived"] or d["p_archived"]):
        return JSONResponse({"error": "Проект или направление в архиве"}, 409)
    if hours == 0 and not note:
        db.execute("DELETE FROM entries WHERE user_id = ? AND direction_id = ? AND day = ?",
                   (uid, did, day))
    else:
        db.execute("""INSERT INTO entries(user_id, project_id, direction_id, day, hours, note)
                      VALUES (?, ?, ?, ?, ?, ?)
                      ON CONFLICT(user_id, direction_id, day)
                      DO UPDATE SET hours = excluded.hours, note = excluded.note""",
                   (uid, d["project_id"], did, day, hours, note))
    return {"ok": True, "hours": hours, "note": note}


@app.post("/api/row/delete")
async def api_row_delete(request: Request, user=Depends(current_user), db=Depends(get_db)):
    body = await request.json()
    uid = int(body.get("user_id") or user["id"])
    _check_edit(db, user, uid)
    start = logic.monday(logic.parse_date(body["week"]))
    locks = logic.Locks(db)
    rows = db.execute("SELECT id, project_id, day FROM entries WHERE user_id = ? AND direction_id = ? "
                      "AND day BETWEEN ? AND ?", (uid, int(body["direction_id"]), start.isoformat(),
                                                  (start + timedelta(days=6)).isoformat())).fetchall()
    kept = 0
    for r in rows:
        if locks.locked(r["project_id"], r["day"]):
            kept += 1
        else:
            db.execute("DELETE FROM entries WHERE id = ?", (r["id"],))
    return {"ok": True, "kept": kept}


@app.post("/api/templates")
async def api_template_create(request: Request, user=Depends(current_user), db=Depends(get_db)):
    body = await request.json()
    uid = int(body.get("user_id") or user["id"])
    _check_edit(db, user, uid)
    name = (body.get("name") or "").strip()[:100]
    rows = body.get("rows") or []
    if not name or not rows:
        return JSONResponse({"error": "Укажите название и хотя бы одну строку"}, 400)
    with_hours, with_notes = bool(body.get("with_hours")), bool(body.get("with_notes"))
    cur = db.execute("INSERT INTO templates(user_id, name, with_hours, with_notes) VALUES (?, ?, ?, ?)",
                     (uid, name, int(with_hours), int(with_notes)))
    for r in rows:
        hours = [float(h or 0) for h in (r.get("hours") or [])][:7] if with_hours else []
        notes = [str(n or "")[:500] for n in (r.get("notes") or [])][:7] if with_notes else []
        db.execute("INSERT INTO template_rows(template_id, direction_id, hours, notes) VALUES (?, ?, ?, ?)",
                   (cur.lastrowid, int(r["direction_id"]), json.dumps(hours), json.dumps(notes, ensure_ascii=False)))
    return {"ok": True, "id": cur.lastrowid}


@app.get("/templates", response_class=HTMLResponse)
def templates_page(request: Request, user=Depends(current_user), db=Depends(get_db)):
    items = []
    for t in db.execute("SELECT * FROM templates WHERE user_id = ? ORDER BY name COLLATE NOCASE",
                        (user["id"],)):
        rows = db.execute("""SELECT p.name AS project, d.name AS direction, tr.hours
            FROM template_rows tr JOIN directions d ON d.id = tr.direction_id
            JOIN projects p ON p.id = d.project_id WHERE tr.template_id = ?
            ORDER BY p.name, d.name""", (t["id"],)).fetchall()
        items.append({**dict(t), "rows": [{**dict(r), "total": sum(json.loads(r["hours"]) or [0])}
                                          for r in rows]})
    return render(request, "templates.html", user, items=items)


@app.post("/templates/{tid}/rename")
def template_rename(request: Request, tid: int, name: str = Form(...), user=Depends(current_user),
                    db=Depends(get_db)):
    db.execute("UPDATE templates SET name = ? WHERE id = ? AND user_id = ?",
               (name.strip()[:100], tid, user["id"]))
    return back("/templates")


@app.post("/templates/{tid}/delete")
def template_delete(request: Request, tid: int, user=Depends(current_user), db=Depends(get_db)):
    db.execute("DELETE FROM templates WHERE id = ? AND user_id = ?", (tid, user["id"]))
    flash(request, "Шаблон удалён")
    return back("/templates")


# ───────────── мой день: плитки и счётчик ─────────────

def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _add_time(db, uid: int, did: int, start: datetime, end: datetime) -> float:
    """Добавляет отрезок времени в табель, разбивая по дням. Возвращает записанные часы."""
    d = db.execute("SELECT project_id FROM directions WHERE id = ?", (did,)).fetchone()
    if not d or end <= start:
        return 0.0
    locks = logic.Locks(db)
    written = 0.0
    cur = start
    while cur < end:
        day_end = datetime.combine(cur.date() + timedelta(days=1), datetime.min.time())
        piece_end = min(end, day_end)
        hours = (piece_end - cur).total_seconds() / 3600
        day = cur.date().isoformat()
        if not locks.locked(d["project_id"], day):
            db.execute("""INSERT INTO entries(user_id, project_id, direction_id, day, hours)
                          VALUES (?, ?, ?, ?, ?)
                          ON CONFLICT(user_id, direction_id, day)
                          DO UPDATE SET hours = MIN(24, ROUND(hours + excluded.hours, 2))""",
                       (uid, d["project_id"], did, day, round(hours, 2)))
            written += hours
        cur = piece_end
    return written


def _stop_timer(db, uid: int) -> float:
    t = db.execute("SELECT * FROM timers WHERE user_id = ?", (uid,)).fetchone()
    if not t:
        return 0.0
    db.execute("DELETE FROM timers WHERE user_id = ?", (uid,))
    return _add_time(db, uid, t["direction_id"], datetime.fromisoformat(t["started_at"]), _now())


def _day_state(db, uid: int):
    today = date.today().isoformat()
    t = db.execute("SELECT direction_id, started_at FROM timers WHERE user_id = ?", (uid,)).fetchone()
    hours = {r["direction_id"]: r["hours"] for r in db.execute(
        "SELECT direction_id, hours FROM entries WHERE user_id = ? AND day = ?", (uid, today))}
    return {
        "active": {"direction_id": t["direction_id"], "started_at": t["started_at"]} if t else None,
        "today": hours,
        "now": _now().isoformat(),
    }


def _tiles(db, uid: int):
    rows = db.execute("""
        SELECT d.id, d.name AS direction, p.id AS project_id, p.name AS project, p.billable
        FROM tiles t JOIN directions d ON d.id = t.direction_id JOIN projects p ON p.id = d.project_id
        WHERE t.user_id = ? AND d.archived = 0 AND p.archived = 0
        ORDER BY t.pos, d.name""", (uid,)).fetchall()
    return [dict(r) for r in rows]


def _seed_tiles(db, uid: int):
    """Первый вход: плитки из направлений, по которым человек работал последний месяц."""
    since = (date.today() - timedelta(days=31)).isoformat()
    recent = db.execute("""
        SELECT e.direction_id FROM entries e JOIN directions d ON d.id = e.direction_id
        JOIN projects p ON p.id = e.project_id
        WHERE e.user_id = ? AND e.day >= ? AND d.archived = 0 AND p.archived = 0
        GROUP BY e.direction_id ORDER BY SUM(e.hours) DESC LIMIT 8""", (uid, since)).fetchall()
    for i, r in enumerate(recent):
        db.execute("INSERT OR IGNORE INTO tiles(user_id, direction_id, pos) VALUES (?, ?, ?)",
                   (uid, r[0], i))


@app.get("/day", response_class=HTMLResponse)
def my_day(request: Request, user=Depends(current_user), db=Depends(get_db)):
    if not db.execute("SELECT 1 FROM tiles WHERE user_id = ? LIMIT 1", (user["id"],)).fetchone():
        _seed_tiles(db, user["id"])
    today = date.today()
    data = {"tiles": _tiles(db, user["id"]), "catalog": _catalog(db), **_day_state(db, user["id"])}
    label = f"{logic.WEEKDAYS_FULL[today.weekday()]}, {today.day} {logic.MONTHS_GEN[today.month - 1]}"
    return render(request, "day.html", user, data=data, day_label=label)


@app.post("/api/timer")
async def api_timer(request: Request, user=Depends(current_user), db=Depends(get_db)):
    """Нажатие на плитку: запустить, переключить или остановить счётчик."""
    body = await request.json()
    did = int(body["direction_id"])
    t = db.execute("SELECT direction_id FROM timers WHERE user_id = ?", (user["id"],)).fetchone()
    _stop_timer(db, user["id"])
    if not t or t["direction_id"] != did:
        d = db.execute("SELECT project_id FROM directions WHERE id = ?", (did,)).fetchone()
        if not d:
            return JSONResponse({"error": "Направление не найдено"}, 404)
        if logic.Locks(db).locked(d["project_id"], date.today().isoformat()):
            return JSONResponse({"error": "Период закрыт — счётчик не запустить"}, 409)
        db.execute("INSERT INTO timers(user_id, direction_id, started_at) VALUES (?, ?, ?)",
                   (user["id"], did, _now().isoformat()))
    return _day_state(db, user["id"])


@app.post("/api/timer/stop")
def api_timer_stop(user=Depends(current_user), db=Depends(get_db)):
    _stop_timer(db, user["id"])
    return _day_state(db, user["id"])


@app.post("/api/tiles")
async def api_tiles(request: Request, user=Depends(current_user), db=Depends(get_db)):
    body = await request.json()
    did = int(body["direction_id"])
    if body.get("remove"):
        db.execute("DELETE FROM tiles WHERE user_id = ? AND direction_id = ?", (user["id"], did))
    else:
        pos = db.execute("SELECT COALESCE(MAX(pos), -1) + 1 FROM tiles WHERE user_id = ?",
                         (user["id"],)).fetchone()[0]
        db.execute("INSERT OR IGNORE INTO tiles(user_id, direction_id, pos) VALUES (?, ?, ?)",
                   (user["id"], did, pos))
    return {"ok": True}


# ───────────── отзывы ─────────────

PAGE_NAMES = {"/day": "Мой день", "/tabel": "Табель", "/reports": "Отчёты", "/invoices": "Счета",
              "/projects": "Проекты", "/clients": "Заказчики", "/people": "Сотрудники",
              "/settings": "Настройки", "/templates": "Шаблоны", "/profile": "Профиль"}


def page_name(path: str) -> str:
    for prefix, name in PAGE_NAMES.items():
        if path.startswith(prefix):
            return name
    return path or "—"


templates.env.globals["page_name"] = page_name


@app.post("/api/feedback")
async def api_feedback(request: Request, user=Depends(current_user), db=Depends(get_db)):
    body = await request.json()
    text = (body.get("text") or "").strip()[:3000]
    if not text:
        return JSONResponse({"error": "Напишите пару слов"}, 400)
    page = str(body.get("page") or "")[:300]
    db.execute("INSERT INTO feedback(user_id, page, text) VALUES (?, ?, ?)", (user["id"], page, text))
    db.commit()
    settings = dbm.get_settings(db)
    if mailer.configured(settings):
        admins = [r[0] for r in db.execute("SELECT login FROM users WHERE role = 'admin' AND active = 1 AND id != ?",
                                            (user["id"],))]
        for to in admins:
            try:
                base = (settings["site_url"] or str(request.base_url)).rstrip("/")
                mailer.send(settings, to, f"Отзыв от {user['name']}",
                            f"{user['name']} ({page_name(page)}):\n\n{text}\n\nВсе отзывы: {base}/feedback\n",
                            mailer.email_html(f"Отзыв от {user['name']}", [text, f"Страница: {page_name(page)}"],
                                              "Открыть отзывы", f"{base}/feedback",
                                              footer=settings.get("org_name") or ""))
            except Exception:
                pass   # отзыв уже сохранён, письмо — только уведомление
    return {"ok": True}


@app.get("/feedback", response_class=HTMLResponse)
def feedback_page(request: Request, all: int = 0, user=Depends(require_admin), db=Depends(get_db)):
    rows = db.execute(f"""SELECT f.*, u.name FROM feedback f JOIN users u ON u.id = f.user_id
                          {'' if all else 'WHERE f.done = 0'} ORDER BY f.done, f.id DESC""").fetchall()
    done_count = db.execute("SELECT COUNT(*) FROM feedback WHERE done = 1").fetchone()[0]
    return render(request, "feedback.html", user, rows=rows, show_all=all, done_count=done_count)


@app.post("/api/feedback/{fid}/done")
def feedback_done(fid: int, user=Depends(require_admin), db=Depends(get_db)):
    db.execute("UPDATE feedback SET done = 1 - done WHERE id = ?", (fid,))
    return {"ok": True}


# ───────────── отчёты ─────────────

def _report_params(request: Request, user, db):
    q = request.query_params
    kind = q.get("period", "month")
    anchor = logic.parse_date(q.get("at"))
    start, end, label, prev_a, next_a = logic.period_range(
        kind, anchor, logic.parse_date(q.get("from"), None) if q.get("from") else None,
        logic.parse_date(q.get("to"), None) if q.get("to") else None)
    group = q.get("group", "project")
    if group not in dict(logic.GROUPS):
        group = "project"
    def _int(name):
        v = q.get(name)
        return int(v) if v and v.isdigit() else None
    uid, pid, cid = _int("user"), _int("project"), _int("client")
    if not can_see_all(user):
        uid = user["id"]
    rows = logic.load_entries(db, start, end, user_id=uid, project_id=pid, client_id=cid)
    items, total = logic.build_report(rows, group)
    return dict(kind=kind, anchor=anchor, start=start, end=end, label=label, prev_a=prev_a,
                next_a=next_a, group=group, uid=uid, pid=pid, cid=cid, rows=rows,
                items=items, total=total)


@app.get("/reports", response_class=HTMLResponse)
def reports(request: Request, user=Depends(current_user), db=Depends(get_db)):
    p = _report_params(request, user, db)
    base = {k: v for k, v in request.query_params.items() if k not in ("at",)}

    def link(**kw):
        params = {**base, **{k: v for k, v in kw.items() if v is not None}}
        for k in [k for k, v in kw.items() if v is None]:
            params.pop(k, None)
        return "/reports?" + urlencode(params)

    sub = {"project": "Сотрудник", "client": "Проект", "user": "Проект", "direction": "Сотрудник"}
    return render(
        request, "reports.html", user, p=p, link=link, periods=logic.PERIODS, groups=logic.GROUPS,
        sub_label=sub[p["group"]],
        people=db.execute("SELECT id, name FROM users ORDER BY name").fetchall(),
        projects=db.execute("SELECT id, name, archived FROM projects ORDER BY archived, name").fetchall(),
        clients=db.execute("SELECT id, name FROM clients ORDER BY name").fetchall(),
        xlsx="/reports.xlsx?" + urlencode({**dict(request.query_params)}),
    )


@app.get("/reports.xlsx")
def reports_xlsx(request: Request, user=Depends(current_user), db=Depends(get_db)):
    p = _report_params(request, user, db)
    groups = dict(logic.GROUPS)
    sub = {"project": "Сотрудник", "client": "Проект", "user": "Проект", "direction": "Сотрудник"}
    content = inv.report_xlsx(f"Отчёт: {p['label']}", p["items"], p["total"], p["rows"],
                              groups[p["group"]], sub[p["group"]], can_see_all(user))
    return _file(content, f"Отчёт {p['start']:%Y-%m-%d} — {p['end']:%Y-%m-%d}.xlsx",
                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _file(content: bytes, filename: str, media: str):
    return Response(content, media_type=media, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


# ───────────── проекты и направления ─────────────

@app.get("/projects", response_class=HTMLResponse)
def projects(request: Request, archived: int = 0, user=Depends(require_viewer), db=Depends(get_db)):
    month = logic.month_start(date.today())
    rows = db.execute("""
        SELECT p.*, COALESCE(c.name, '') AS client,
               (SELECT COUNT(*) FROM directions d WHERE d.project_id = p.id AND d.archived = 0) AS dirs,
               (SELECT COALESCE(SUM(hours), 0) FROM entries e WHERE e.project_id = p.id
                  AND e.day >= ?) AS month_hours
        FROM projects p LEFT JOIN clients c ON c.id = p.client_id
        WHERE p.archived = ? ORDER BY c.name COLLATE NOCASE, p.name COLLATE NOCASE""",
                      (month.isoformat(), archived)).fetchall()
    clients = db.execute("SELECT id, name FROM clients WHERE archived = 0 ORDER BY name").fetchall()
    return render(request, "projects.html", user, projects=rows, clients=clients, archived=archived)


@app.post("/projects")
def project_create(request: Request, name: str = Form(...), client_id: str = Form(""),
                   billable: str = Form(""), directions: str = Form(""),
                   user=Depends(require_admin), db=Depends(get_db)):
    cur = db.execute("INSERT INTO projects(name, client_id, billable) VALUES (?, ?, ?)",
                     (name.strip(), int(client_id) if client_id else None, int(bool(billable))))
    names = [n.strip() for n in directions.replace(",", "\n").splitlines() if n.strip()] or ["Общее"]
    for n in names:
        db.execute("INSERT INTO directions(project_id, name) VALUES (?, ?)", (cur.lastrowid, n))
    flash(request, "Проект создан")
    return back(f"/projects/{cur.lastrowid}")


@app.get("/projects/{pid}", response_class=HTMLResponse)
def project_page(request: Request, pid: int, user=Depends(require_viewer), db=Depends(get_db)):
    project = db.execute("SELECT p.*, c.name AS client FROM projects p LEFT JOIN clients c "
                         "ON c.id = p.client_id WHERE p.id = ?", (pid,)).fetchone()
    if not project:
        raise HTTPException(404)
    dirs = db.execute("""SELECT d.*, (SELECT COALESCE(SUM(hours), 0) FROM entries e
                         WHERE e.direction_id = d.id) AS hours
                         FROM directions d WHERE project_id = ? ORDER BY archived, name COLLATE NOCASE""",
                      (pid,)).fetchall()
    people = []
    for u in db.execute("SELECT id, name FROM users WHERE active = 1 ORDER BY name"):
        own = logic.current_rate(db, u["id"], pid)
        base = logic.current_rate(db, u["id"], None)
        history = db.execute("SELECT rate, valid_from FROM rates WHERE user_id = ? AND project_id = ? "
                             "ORDER BY valid_from DESC", (u["id"], pid)).fetchall()
        people.append({"id": u["id"], "name": u["name"], "own": own, "base": base, "history": history})
    clients = db.execute("SELECT id, name FROM clients WHERE archived = 0 OR id = ? ORDER BY name",
                         (project["client_id"],)).fetchall()
    return render(request, "project.html", user, project=project, dirs=dirs, people=people,
                  clients=clients, today=date.today().replace(day=1).isoformat())


@app.post("/projects/{pid}")
def project_update(request: Request, pid: int, name: str = Form(...), client_id: str = Form(""),
                   billable: str = Form(""), archived: str = Form(""), note: str = Form(""),
                   user=Depends(require_admin), db=Depends(get_db)):
    db.execute("UPDATE projects SET name = ?, client_id = ?, billable = ?, archived = ?, note = ? "
               "WHERE id = ?", (name.strip(), int(client_id) if client_id else None,
                                int(bool(billable)), int(bool(archived)), note.strip(), pid))
    flash(request, "Сохранено")
    return back(f"/projects/{pid}")


@app.post("/projects/{pid}/directions")
def direction_add(request: Request, pid: int, name: str = Form(...), user=Depends(require_admin),
                  db=Depends(get_db)):
    for n in [n.strip() for n in name.replace(",", "\n").splitlines() if n.strip()]:
        db.execute("INSERT INTO directions(project_id, name) VALUES (?, ?)", (pid, n))
    return back(f"/projects/{pid}#directions")


@app.post("/directions/{did}")
def direction_update(request: Request, did: int, name: str = Form(""), action: str = Form("save"),
                     user=Depends(require_admin), db=Depends(get_db)):
    d = db.execute("SELECT * FROM directions WHERE id = ?", (did,)).fetchone()
    if not d:
        raise HTTPException(404)
    if action == "archive":
        db.execute("UPDATE directions SET archived = 1 - archived WHERE id = ?", (did,))
    elif action == "delete":
        used = db.execute("SELECT 1 FROM entries WHERE direction_id = ? LIMIT 1", (did,)).fetchone()
        if used:
            flash(request, "По направлению уже есть часы — его можно только убрать в архив", "error")
        else:
            for table in ("template_rows", "tiles", "timers"):
                db.execute(f"DELETE FROM {table} WHERE direction_id = ?", (did,))
            db.execute("DELETE FROM directions WHERE id = ?", (did,))
    elif name.strip():
        db.execute("UPDATE directions SET name = ? WHERE id = ?", (name.strip(), did))
    return back(f"/projects/{d['project_id']}#directions")


def _add_rate(db, request, user_id: int, project_id, rate: str, valid_from: str):
    if not rate.strip():
        if project_id is not None:
            # пустое поле — вернуться к базовой ставке с указанной даты
            db.execute("DELETE FROM rates WHERE user_id = ? AND project_id = ? AND valid_from >= ?",
                       (user_id, project_id, valid_from))
        return
    try:
        value = float(rate.replace(",", ".").replace(" ", ""))
    except ValueError:
        flash(request, "Ставка должна быть числом", "error")
        return
    db.execute("DELETE FROM rates WHERE user_id = ? AND project_id IS ? AND valid_from = ?",
               (user_id, project_id, valid_from))
    db.execute("INSERT INTO rates(user_id, project_id, rate, valid_from) VALUES (?, ?, ?, ?)",
               (user_id, project_id, value, valid_from))
    flash(request, "Ставка сохранена")


@app.post("/projects/{pid}/rates")
def project_rate(request: Request, pid: int, user_id: int = Form(...), rate: str = Form(""),
                 valid_from: str = Form(...), user=Depends(require_admin), db=Depends(get_db)):
    _add_rate(db, request, user_id, pid, rate, logic.parse_date(valid_from).isoformat())
    return back(f"/projects/{pid}#rates")


# ───────────── заказчики ─────────────

CLIENT_FIELDS = ["name", "legal_name", "inn", "kpp", "ogrn", "address", "bank_name", "bik",
                 "account", "corr_account", "contract", "email", "phone"]


@app.get("/clients", response_class=HTMLResponse)
def clients(request: Request, user=Depends(require_viewer), db=Depends(get_db)):
    rows = db.execute("""SELECT c.*, (SELECT COUNT(*) FROM projects p WHERE p.client_id = c.id
                         AND p.archived = 0) AS projects FROM clients c
                         ORDER BY c.archived, c.name COLLATE NOCASE""").fetchall()
    return render(request, "clients.html", user, clients=rows)


@app.get("/clients/new", response_class=HTMLResponse)
def client_new(request: Request, user=Depends(require_admin)):
    return render(request, "client.html", user, client=None, projects=[])


@app.get("/clients/{cid}", response_class=HTMLResponse)
def client_page(request: Request, cid: int, user=Depends(require_viewer), db=Depends(get_db)):
    c = db.execute("SELECT * FROM clients WHERE id = ?", (cid,)).fetchone()
    if not c:
        raise HTTPException(404)
    projects = db.execute("SELECT * FROM projects WHERE client_id = ? ORDER BY archived, name",
                          (cid,)).fetchall()
    return render(request, "client.html", user, client=c, projects=projects)


@app.post("/clients/save")
async def client_save(request: Request, user=Depends(require_admin), db=Depends(get_db)):
    form = await request.form()
    values = {f: str(form.get(f, "")).strip() for f in CLIENT_FIELDS}
    if not values["name"]:
        flash(request, "Укажите краткое название", "error")
        return back("/clients/new")
    archived = int(bool(form.get("archived")))
    cid = form.get("id")
    if cid:
        sets = ", ".join(f"{f} = ?" for f in CLIENT_FIELDS)
        db.execute(f"UPDATE clients SET {sets}, archived = ? WHERE id = ?",
                   (*values.values(), archived, int(cid)))
    else:
        cols = ", ".join(CLIENT_FIELDS)
        cur = db.execute(f"INSERT INTO clients({cols}) VALUES ({', '.join('?' * len(CLIENT_FIELDS))})",
                         tuple(values.values()))
        cid = cur.lastrowid
    flash(request, "Реквизиты сохранены")
    return back(f"/clients/{cid}")


# ───────────── сотрудники ─────────────

@app.get("/people", response_class=HTMLResponse)
def people(request: Request, user=Depends(require_viewer), db=Depends(get_db)):
    month = logic.month_start(date.today()).isoformat()
    rows = []
    for u in db.execute("SELECT * FROM users ORDER BY active DESC, name"):
        base = logic.current_rate(db, u["id"], None)
        hours = db.execute("SELECT COALESCE(SUM(hours), 0) FROM entries WHERE user_id = ? AND day >= ?",
                           (u["id"], month)).fetchone()[0]
        rows.append({**dict(u), "base": base, "month_hours": hours})
    return render(request, "people.html", user, people=rows)


@app.post("/people")
def person_create(request: Request, name: str = Form(...), email: str = Form(...),
                  role: str = Form("employee"), rate: str = Form(""),
                  user=Depends(require_admin), db=Depends(get_db)):
    email = norm_email(email)
    if role not in ROLES:
        role = "employee"
    if "@" not in email:
        flash(request, "Укажите почту сотрудника", "error")
        return back("/people")
    if db.execute("SELECT 1 FROM users WHERE login = ?", (email,)).fetchone():
        flash(request, "Сотрудник с такой почтой уже есть", "error")
        return back("/people")
    # пароль задаст сам сотрудник по ссылке из письма
    cur = db.execute("INSERT INTO users(login, name, password_hash, role) VALUES (?, ?, ?, ?)",
                     (email, name.strip(), hash_password(secrets.token_urlsafe(24)), role))
    if rate.strip():
        _add_rate(db, request, cur.lastrowid, None, rate, "2000-01-01")
    person = dict(db.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone())
    _send_link(request, db, person, invite=True)
    return back("/people")


@app.post("/people/{uid}/invite")
def person_invite(request: Request, uid: int, user=Depends(require_admin), db=Depends(get_db)):
    person = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if not person:
        raise HTTPException(404)
    _send_link(request, db, dict(person), invite=person["last_login"] is None)
    from_list = (request.headers.get("referer") or "").rstrip("/").endswith("/people")
    return back("/people" if from_list else f"/people/{uid}")


@app.post("/people/invite-all")
def people_invite_all(request: Request, user=Depends(require_admin), db=Depends(get_db)):
    waiting = db.execute("SELECT * FROM users WHERE active = 1 AND last_login IS NULL AND id != ?",
                         (user["id"],)).fetchall()
    for person in waiting:
        _send_link(request, db, dict(person), invite=True)
    if not waiting:
        flash(request, "Все сотрудники уже входили в систему")
    return back("/people")


@app.get("/people/{uid}", response_class=HTMLResponse)
def person_page(request: Request, uid: int, user=Depends(require_viewer), db=Depends(get_db)):
    person = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if not person:
        raise HTTPException(404)
    base_history = db.execute("SELECT rate, valid_from FROM rates WHERE user_id = ? AND project_id IS NULL "
                              "ORDER BY valid_from DESC", (uid,)).fetchall()
    project_rates = db.execute("""
        SELECT p.id, p.name, r.rate, r.valid_from FROM rates r JOIN projects p ON p.id = r.project_id
        WHERE r.user_id = ? ORDER BY p.name, r.valid_from DESC""", (uid,)).fetchall()
    return render(request, "person.html", user, person=person, base_history=base_history,
                  project_rates=project_rates, today=date.today().replace(day=1).isoformat())


@app.post("/people/{uid}")
def person_update(request: Request, uid: int, name: str = Form(...), login: str = Form(...),
                  role: str = Form(...), active: str = Form(""),
                  user=Depends(require_admin), db=Depends(get_db)):
    login = norm_email(login)
    if uid == user["id"] and (role != "admin" or not active):
        flash(request, "Нельзя лишить себя прав руководителя или отключить свою учётную запись", "error")
        return back(f"/people/{uid}")
    if role not in ROLES:
        raise HTTPException(400)
    if db.execute("SELECT 1 FROM users WHERE login = ? AND id != ?", (login.strip(), uid)).fetchone():
        flash(request, "Сотрудник с такой почтой уже есть", "error")
        return back(f"/people/{uid}")
    db.execute("UPDATE users SET name = ?, login = ?, role = ?, active = ? WHERE id = ?",
               (name.strip(), login, role, int(bool(active)), uid))
    flash(request, "Сохранено")
    return back(f"/people/{uid}")


@app.post("/people/{uid}/rates")
def person_rate(request: Request, uid: int, rate: str = Form(...), valid_from: str = Form(...),
                user=Depends(require_admin), db=Depends(get_db)):
    _add_rate(db, request, uid, None, rate, logic.parse_date(valid_from).isoformat())
    return back(f"/people/{uid}")


# ───────────── счета ─────────────

@app.get("/invoices", response_class=HTMLResponse)
def invoices_page(request: Request, month: str | None = None, user=Depends(require_viewer),
                  db=Depends(get_db)):
    m = logic.parse_date(month + "-01" if month else None,
                         logic.add_months(date.today(), -1))
    m = logic.month_start(m)
    key = logic.month_key(m)
    rows = logic.load_entries(db, m, logic.month_end(m))
    by_project: dict[int, dict] = {}
    for r in rows:
        if not r["billable"]:
            continue
        p = by_project.setdefault(r["project_id"], {"id": r["project_id"], "name": r["project_name"],
                                                    "client": r["client_name"], "client_id": r["client_id"],
                                                    "hours": 0.0, "amount": 0.0, "people": set()})
        p["hours"] += r["hours"]
        p["amount"] += r["amount"]
        p["people"].add(r["user_name"])
    issued = {r["project_id"]: r for r in db.execute(
        "SELECT * FROM invoices WHERE period = ? AND status = 'issued'", (key,))}
    for pid, r in issued.items():
        if pid not in by_project:
            by_project[pid] = {"id": pid, "name": json.loads(r["data"])["project"], "client": "",
                               "client_id": None, "hours": r["hours"], "amount": r["amount"],
                               "people": set()}
    clients_ok = {r["id"]: bool(r["inn"] and (r["legal_name"] or r["name"]))
                  for r in db.execute("SELECT id, inn, legal_name, name FROM clients")}
    items = sorted(by_project.values(), key=lambda p: (p["client"].lower(), p["name"].lower()))
    for p in items:
        p["invoice"] = issued.get(p["id"])
        p["requisites_ok"] = clients_ok.get(p["client_id"], False)
    recent = db.execute("""SELECT i.*, p.name AS project FROM invoices i JOIN projects p
                           ON p.id = i.project_id ORDER BY i.id DESC LIMIT 30""").fetchall()
    closed = db.execute("SELECT c.*, u.name AS by_name FROM closed_months c LEFT JOIN users u "
                        "ON u.id = c.closed_by ORDER BY month DESC").fetchall()
    return render(request, "invoices.html", user, items=items, month=key, title_month=logic.month_label(key),
                  prev=logic.month_key(logic.add_months(m, -1)), next=logic.month_key(logic.add_months(m, 1)),
                  recent=recent, closed=closed, is_closed=any(c["month"] == key for c in closed),
                  today=date.today().isoformat(),
                  total_amount=sum(p["amount"] for p in items if not p["invoice"]))


@app.post("/invoices")
def invoice_issue(request: Request, project_id: int = Form(...), period: str = Form(...),
                  issued_on: str = Form(""), user=Depends(require_viewer), db=Depends(get_db)):
    if db.execute("SELECT 1 FROM invoices WHERE project_id = ? AND period = ? AND status = 'issued'",
                  (project_id, period)).fetchone():
        flash(request, "Счёт за этот месяц уже выставлен", "error")
        return back(f"/invoices?month={period}")
    project = db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not project or not project["billable"]:
        flash(request, "Проект не оплачиваемый", "error")
        return back(f"/invoices?month={period}")
    data = inv.build_invoice(db, project_id, period)
    if not data["lines"]:
        flash(request, "За этот месяц по проекту нет часов", "error")
        return back(f"/invoices?month={period}")
    issued = logic.parse_date(issued_on)
    seq = db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM invoices WHERE year = ?",
                     (issued.year,)).fetchone()[0]
    prefix = dbm.get_settings(db)["invoice_prefix"]
    cur = db.execute("""INSERT INTO invoices(number, year, seq, project_id, period, issued_on, created_by,
                        hours, amount, vat, total, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                     (f"{prefix}{seq}", issued.year, seq, project_id, period, issued.isoformat(),
                      user["id"], data["hours"], data["amount"], data["vat"], data["total"],
                      json.dumps(data, ensure_ascii=False)))
    flash(request, f"Счёт № {prefix}{seq} выставлен. Часы по проекту за {logic.month_label(period)} "
                   f"закрыты для изменений.")
    return back(f"/invoices/{cur.lastrowid}")


def _invoice(db, iid: int):
    r = db.execute("SELECT * FROM invoices WHERE id = ?", (iid,)).fetchone()
    if not r:
        raise HTTPException(404)
    return {**dict(r), "data": json.loads(r["data"])}


@app.get("/invoices/{iid}", response_class=HTMLResponse)
def invoice_page(request: Request, iid: int, user=Depends(require_viewer), db=Depends(get_db)):
    i = _invoice(db, iid)
    return render(request, "invoice.html", user, inv=i, d=i["data"], line_title=inv.line_title,
                  vat_label=inv.vat_label(i["data"]), words=logic.money_in_words(i["data"]["total"]))


@app.get("/invoices/{iid}/pdf")
def invoice_pdf(iid: int, user=Depends(require_viewer), db=Depends(get_db)):
    i = _invoice(db, iid)
    return _file(inv.invoice_pdf(i), f"Счёт {i['number']} — {i['data']['project']}.pdf", "application/pdf")


@app.get("/invoices/{iid}/xlsx")
def invoice_xlsx(iid: int, user=Depends(require_viewer), db=Depends(get_db)):
    i = _invoice(db, iid)
    return _file(inv.invoice_xlsx(i), f"Счёт {i['number']} — {i['data']['project']}.xlsx",
                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.post("/invoices/{iid}/cancel")
def invoice_cancel(request: Request, iid: int, user=Depends(require_admin), db=Depends(get_db)):
    db.execute("UPDATE invoices SET status = 'cancelled' WHERE id = ?", (iid,))
    flash(request, "Счёт аннулирован, часы снова можно менять")
    return back(f"/invoices/{iid}")


@app.post("/months/close")
def month_close(request: Request, month: str = Form(...), user=Depends(require_viewer),
                db=Depends(get_db)):
    db.execute("INSERT OR IGNORE INTO closed_months(month, closed_by) VALUES (?, ?)", (month, user["id"]))
    flash(request, f"{logic.month_label(month).capitalize()} закрыт: часы больше нельзя менять")
    return back(f"/invoices?month={month}")


@app.post("/months/reopen")
def month_reopen(request: Request, month: str = Form(...), user=Depends(require_admin),
                 db=Depends(get_db)):
    db.execute("DELETE FROM closed_months WHERE month = ?", (month,))
    flash(request, f"{logic.month_label(month).capitalize()} снова открыт")
    return back(f"/invoices?month={month}")


# ───────────── настройки ─────────────

@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, user=Depends(require_admin), db=Depends(get_db)):
    s = dbm.get_settings(db)
    from urllib.parse import urlparse
    return render(request, "settings.html", user, s=s, local_mail=os.environ.get("TABEL_LOCAL_MAIL") == "1",
                  site_host=urlparse(s["site_url"] or "").hostname or "сервера")


@app.post("/settings")
async def settings_save(request: Request, user=Depends(require_admin), db=Depends(get_db)):
    form = await request.form()
    dbm.save_settings(db, {k: str(v) for k, v in form.items()})
    flash(request, "Настройки сохранены")
    return back("/settings")

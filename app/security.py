"""Пароли, сессии, роли."""
import hashlib
import hmac
import os
import secrets

from fastapi import Depends, HTTPException, Request

from .db import BASE_DIR, get_db

ROLES = {"admin": "Руководитель", "accountant": "Бухгалтер", "employee": "Сотрудник"}
_ITER = 240_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITER)
    return f"pbkdf2${_ITER}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, digest = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(calc.hex(), digest)
    except (ValueError, TypeError):
        return False


def secret_key() -> str:
    key = os.environ.get("TABEL_SECRET")
    if key:
        return key
    path = BASE_DIR / "data" / ".secret"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(secrets.token_urlsafe(48))
        path.chmod(0o600)
    return path.read_text().strip()


class LoginRequired(Exception):
    pass


def current_user(request: Request, db=Depends(get_db)):
    uid = request.session.get("uid")
    if not uid:
        raise LoginRequired()
    user = db.execute("SELECT * FROM users WHERE id = ? AND active = 1", (uid,)).fetchone()
    if not user:
        request.session.clear()
        raise LoginRequired()
    return dict(user)


def can_see_all(user) -> bool:
    return user["role"] in ("admin", "accountant")


def is_admin(user) -> bool:
    return user["role"] == "admin"


def require_admin(user=Depends(current_user)):
    if not is_admin(user):
        raise HTTPException(403, "Доступно только руководителю")
    return user


def require_viewer(user=Depends(current_user)):
    if not can_see_all(user):
        raise HTTPException(403, "Недостаточно прав")
    return user

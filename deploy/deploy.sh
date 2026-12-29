#!/usr/bin/env bash
# Выкладка новой версии: ./deploy/deploy.sh            — только код
#                         ./deploy/deploy.sh --with-db  — код + текущая база (первый раз)
set -euo pipefail
cd "$(dirname "$0")/.."
# адрес сервера и домен — в deploy/local.env (в git не попадает), см. README
[ -f deploy/local.env ] && . deploy/local.env
HOST="${TABEL_HOST:?укажите TABEL_HOST в deploy/local.env, например root@1.2.3.4}"
DOMAIN="${TABEL_DOMAIN:?укажите TABEL_DOMAIN в deploy/local.env, например tabel.example.ru}"

ssh "$HOST" 'test -f /etc/systemd/system/tabel.service' || {
  echo "→ первичная настройка сервера"
  ssh "$HOST" "bash -s $DOMAIN" < deploy/server-setup.sh
}

echo "→ код"
rsync -az --delete --exclude '__pycache__' \
  app pyproject.toml uv.lock .python-version README.md import_clockify.py "$HOST:/opt/tabel/app/"

if [ "${1:-}" = "--with-db" ]; then
  echo "→ база"
  sqlite3 data/tabel.db ".backup /tmp/tabel-upload.db"
  ssh "$HOST" 'systemctl stop tabel 2>/dev/null; test -f /opt/tabel/data/tabel.db && cp /opt/tabel/data/tabel.db /opt/tabel/backups/before-upload-$(date +%F-%H%M).db || true'
  rsync -az /tmp/tabel-upload.db "$HOST:/opt/tabel/data/tabel.db"
  rm -f /tmp/tabel-upload.db
fi

ssh "$HOST" "chown -R tabel:tabel /opt/tabel && cd /opt/tabel/app && sudo -u tabel -H /opt/tabel/.local/bin/uv sync --frozen --no-dev -q && systemctl restart tabel"
ssh "$HOST" 'for i in $(seq 1 30); do curl -sf -o /dev/null http://127.0.0.1:8010/login && break; sleep 1; done; systemctl is-active tabel; curl -s -o /dev/null -w "приложение отвечает: %{http_code}\n" http://127.0.0.1:8010/login'
echo "Готово: https://$DOMAIN"

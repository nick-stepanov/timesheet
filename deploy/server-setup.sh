#!/usr/bin/env bash
# Первичная настройка сервера (Ubuntu 24.04 с панелью ISPmanager).
# Запускается на сервере от root, повторный запуск безопасен.
# Использует уже установленный nginx панели; свой конфиг кладёт в sites-enabled — панель его не трогает.
set -euo pipefail
DOMAIN="${1:?укажите домен}"
EMAIL="${2:-}"

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q curl sqlite3 certbot rsync

# пользователь и папки приложения
id tabel >/dev/null 2>&1 || useradd --system --create-home --home-dir /opt/tabel --shell /usr/sbin/nologin tabel
mkdir -p /opt/tabel/app /opt/tabel/data /opt/tabel/backups /var/www/certbot
chown -R tabel:tabel /opt/tabel
chmod 750 /opt/tabel/data /opt/tabel/backups

# uv — менеджер Python
if [ ! -x /opt/tabel/.local/bin/uv ]; then
  sudo -u tabel -H bash -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
fi

# секрет для подписи сессий — создаётся один раз
if [ ! -f /etc/tabel.env ]; then
  {
    echo "TABEL_SECRET=$(head -c 48 /dev/urandom | base64 | tr -d '\n/+=')"
    echo "TABEL_DB=/opt/tabel/data/tabel.db"
    echo "TZ=Europe/Moscow"
    echo "TABEL_HTTPS=1"
    echo "TABEL_LOCAL_MAIL=1"
  } > /etc/tabel.env
  chmod 600 /etc/tabel.env
fi

cat > /etc/systemd/system/tabel.service <<UNIT
[Unit]
Description=Табель учёта времени
After=network.target

[Service]
User=tabel
WorkingDirectory=/opt/tabel/app
EnvironmentFile=/etc/tabel.env
ExecStart=/opt/tabel/.local/bin/uv run --frozen --no-dev uvicorn app.main:app --host 127.0.0.1 --port 8010 --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

CONF=/etc/nginx/sites-enabled/tabel-$DOMAIN.conf
CERT=/etc/letsencrypt/live/$DOMAIN/fullchain.pem

write_http() {
  cat > "$CONF" <<NGINX
server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://\$host\$request_uri; }
}
NGINX
}

write_https() {
  write_http
  cat >> "$CONF" <<NGINX

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name $DOMAIN;
    ssl_certificate     $CERT;
    ssl_certificate_key /etc/letsencrypt/live/$DOMAIN/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    add_header Strict-Transport-Security "max-age=31536000" always;
    client_max_body_size 10m;
    gzip on;
    gzip_types text/css application/javascript application/json;

    location / {
        proxy_pass http://127.0.0.1:8010;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 60s;
    }
}
NGINX
}

# сертификат: сначала только HTTP-сервер для проверки домена, потом полный конфиг
if [ ! -f "$CERT" ]; then
  write_http
  nginx -t && systemctl reload nginx
  certbot certonly --webroot -w /var/www/certbot -d "$DOMAIN" --non-interactive --agree-tos \
    ${EMAIL:+--email "$EMAIL"} ${EMAIL:---register-unsafely-without-email}
fi
write_https
nginx -t && systemctl reload nginx

# после продления сертификата — перечитать nginx
mkdir -p /etc/letsencrypt/renewal-hooks/deploy
printf '#!/bin/sh\nsystemctl reload nginx\n' > /etc/letsencrypt/renewal-hooks/deploy/reload-nginx
chmod +x /etc/letsencrypt/renewal-hooks/deploy/reload-nginx

# ежедневная резервная копия базы, хранится 30 дней
cat > /etc/cron.daily/tabel-backup <<'CRON'
#!/bin/sh
[ -f /opt/tabel/data/tabel.db ] || exit 0
sqlite3 /opt/tabel/data/tabel.db ".backup /opt/tabel/backups/tabel-$(date +%F).db"
find /opt/tabel/backups -name 'tabel-*.db' -mtime +30 -delete
CRON
chmod +x /etc/cron.daily/tabel-backup

systemctl daemon-reload
systemctl enable tabel >/dev/null
echo "Сервер готов"

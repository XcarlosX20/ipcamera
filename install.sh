#!/usr/bin/env bash
# Instalador reproducible del stack MediaMTX + Portal Web + Nginx (Ubuntu 24.04 amd64)
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Ejecuta como root: sudo bash install.sh" >&2
  exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MTX_VER="v1.22.1"

echo "==> 1. Instalando dependencias (nginx-light, jq, ffmpeg)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends nginx-light jq ffmpeg curl tar python3

echo "==> 2. Creando usuario mediamtx y directorios..."
if ! id -u mediamtx >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin mediamtx
fi
mkdir -p /opt/mediamtx /opt/camaras-portal/static /etc/camaras-portal /media/seguridad/videos/mediamtx

echo "==> 3. Instalando MediaMTX ${MTX_VER}..."
curl -fsSL --retry 3 "https://github.com/bluenviron/mediamtx/releases/download/${MTX_VER}/mediamtx_${MTX_VER}_linux_amd64.tar.gz" -o /tmp/mediamtx.tar.gz
tar -xzf /tmp/mediamtx.tar.gz -C /opt/mediamtx mediamtx
rm -f /tmp/mediamtx.tar.gz
chmod 755 /opt/mediamtx/mediamtx

if [[ ! -f /opt/mediamtx/mediamtx.yml ]]; then
  install -m 600 -o mediamtx -g mediamtx "${REPO_DIR}/deploy/mediamtx.example.yml" /opt/mediamtx/mediamtx.yml
  echo "    Creado /opt/mediamtx/mediamtx.yml desde plantilla (recuerda poner tus IPs y claves RTSP)."
fi
chown -R mediamtx:mediamtx /opt/mediamtx /media/seguridad/videos/mediamtx

echo "==> 4. Instalando portal web, API y hls.js local..."
install -m 755 -o root -g root "${REPO_DIR}/deploy/portal/portal_api.py" /opt/camaras-portal/portal_api.py
install -m 644 -o root -g root "${REPO_DIR}/deploy/portal/index.html" /opt/camaras-portal/index.html
install -m 755 -o root -g root "${REPO_DIR}/deploy/portal/camaras-passwd" /usr/local/bin/camaras-passwd
curl -fsSL --retry 3 "https://cdn.jsdelivr.net/npm/hls.js@1.5.17/dist/hls.min.js" -o /opt/camaras-portal/static/hls.min.js
chmod 644 /opt/camaras-portal/static/hls.min.js

echo "==> 5. Configurando Nginx (puerto 8765)..."
install -m 644 -o root -g root "${REPO_DIR}/deploy/nginx/camaras-portal.conf" /etc/nginx/sites-available/camaras-portal
ln -sf /etc/nginx/sites-available/camaras-portal /etc/nginx/sites-enabled/camaras-portal
[[ -L /etc/nginx/sites-enabled/default ]] && unlink /etc/nginx/sites-enabled/default
nginx -t

echo "==> 6. Instalando limpieza rotativa de disco (90% -> 60%)..."
install -m 755 -o root -g root "${REPO_DIR}/deploy/scripts/cleanup_videos.sh" /usr/local/bin/cleanup_videos.sh
cat > /etc/cron.d/cleanup-videos << 'CRON_EOF'
# Verificar cada 15 minutos el uso de disco y limpiar si llega al 90% hasta dejarlo en 60%
*/15 * * * * root /usr/local/bin/cleanup_videos.sh >> /var/log/cleanup_videos.log 2>&1
CRON_EOF
chmod 644 /etc/cron.d/cleanup-videos

echo "==> 7. Habilitando e iniciando servicios systemd..."
install -m 644 -o root -g root "${REPO_DIR}/deploy/systemd/mediamtx.service" /etc/systemd/system/mediamtx.service
install -m 644 -o root -g root "${REPO_DIR}/deploy/systemd/camaras-portal.service" /etc/systemd/system/camaras-portal.service
systemctl daemon-reload
systemctl enable --now mediamtx.service camaras-portal.service nginx.service
systemctl reload nginx.service

echo ""
echo "Despliegue completado."
echo "1) Configura tus camaras RTSP en: /opt/mediamtx/mediamtx.yml && sudo systemctl restart mediamtx"
echo "2) Define la clave de administrador del portal: sudo camaras-passwd"
echo "3) Accede localmente en: http://$(hostname -I | awk '{print $1}'):8765"

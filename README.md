# Servidor Comunitario de Cámaras IP (MediaMTX + Portal Web + Cloudflare Tunnel)

Sistema ligero de videovigilancia comunitaria para ingerir flujos **RTSP H.264** (cámaras TP-Link Tapo), grabar **24/7 sin recodificación** (*zero-transcode passthrough*) y ofrecer **vista en vivo HLS + historial de grabaciones** detrás de un túnel de Cloudflare (`https://camaras.ejemplo.com/`), diseñado para correr en hardware modesto como una **Canaima (Intel Atom N455, 2 GB RAM)** con Ubuntu Server 24.04 LTS.

> **Evolución del proyecto:** la versión inicial ([commit `4eb01fb`](https://github.com/XcarlosX20/ipcamera/tree/4eb01fb)) usaba **MotionEye en Docker**, que decodificaba y recodificaba video por CPU, saturando una Intel Core i3-4000M al **~96.8% de CPU**, alcanzando **96–97 °C** y consumiendo **~180–200 GB/día** para 2 cámaras. La arquitectura actual con **MediaMTX nativo + remux `-c:v copy`** elimina la recodificación y permite operar ambas cámaras en **2K (`2304×1296` @ 15 fps)** incluso en una Canaima Atom N455 con **>54% de CPU libre** y **~487 MiB de RAM total usada**.

---

## 1. Arquitectura actual

```mermaid
flowchart LR
    C1["Cámara Tapo 1<br/>RTSP H.264 (TCP)"] -->|"1 sesión RTSP"| MTX["MediaMTX v1.22.1<br/>(127.0.0.1:8554 / :8888)"]
    C2["Cámara Tapo 2<br/>RTSP H.264 (TCP)"] -->|"1 sesión RTSP"| MTX
    MTX -->|"ffmpeg -c:v copy -an<br/>(elimina audio G.711)"| REC["Grabación fMP4 24/7<br/>(segmentos 15 min, retención 7d)"]
    MTX -->|"HLS fMP4 en RAM<br/>(/dev/shm/mediamtx-hls)"| NGX["Nginx (:8765)"]
    API["Portal API Python<br/>(127.0.0.1:8766)<br/>Lectura pública / Borrado Admin"] --> NGX
    NGX -->|"HTTPS vía cloudflared"| CF["Cloudflare Tunnel<br/>(camaras.ejemplo.com)"]
    CF --> V["Vecinos (Navegador / iOS / Android)"]
```

### Decisiones técnicas clave
1. **Cero recodificación de video (`-c:v copy`):** se toma el flujo H.264 nativo de las cámaras Tapo y se empaqueta directamente en `fMP4` sin decodificar ni re-comprimir fotogramas.
2. **Una sola sesión RTSP por cámara (`cam*_raw` → `ffmpeg` → `cam*`):** las cámaras Tapo limitan las conexiones RTSP concurrentes (~2). MediaMTX mantiene una única conexión fuente y un proceso `ffmpeg` local descarta la pista de audio `G.711` (`-an`) y normaliza marcas de tiempo (`-use_wallclock_as_timestamps 1`) para evitar desincronizaciones (*drift*) y fallos en navegadores HTML5.
3. **HLS en RAM (`/dev/shm/mediamtx-hls`):** los segmentos temporales de vista en vivo nunca escriben al disco mecánico.
4. **Acceso abierto para lectura, borrado protegido para administrador:** cualquier vecino con el enlace puede ver el vivo y descargar/reproducir grabaciones (`HTTP 206 Range`), mientras que eliminar clips o días completos exige autenticarse en **`🔒 Admin`** (`scrypt` + cookie `HttpOnly; SameSite=Strict` + cabecera anti-CSRF + bloqueo tras 5 intentos fallidos).
5. **Costo $0 en Cloudflare:** solo se usa **Cloudflare Tunnel (`cloudflared`)** apuntando a `http://localhost:8765`, sin utilizar Cloudflare Stream ni almacenamiento R2.

---

## 2. Benchmark real medido en producción

Pruebas reales ejecutadas el **12 de diciembre de 2026** con **2 cámaras Tapo en 2K (`2304×1296` @ 15 fps)** grabando continuamente en `fMP4` y sirviendo HLS sobre `https://camaras.ejemplo.com/`:

| Métrica | Antes (MotionEye + Docker en VIT P2412) | Nuevo stack en VIT P2412 | Nuevo stack en **Canaima Letras Azules** |
|---|---|---|---|
| **CPU del servidor** | Intel Core i3-4000M (2C/4T @ 2.4 GHz) | Intel Core i3-4000M (2C/4T @ 2.4 GHz) | **Intel Atom N455 (1C/2T @ 1.66 GHz)** |
| **RAM total del equipo** | 5.7 GiB | 5.7 GiB | **1.9 GiB (1957 MiB)** |
| **Uso de CPU del stack** | **~96.8%** *(con 1 sola cámara)* | **~24% total** *(ambas cámaras)* | **~44–46% total (~54–61% CPU libre)** |
| **RAM usada total del SO** | Docker + MotionEye (~260+ MiB + daemon) | ~667 MiB usadas (5.1 GiB disp.) | **487 MiB usadas (1,470 MiB disp., 0 B swap)** |
| **Temperatura medida** | **85–97 °C** *(apagados térmicos)* | **42–52 °C** | **74–77 °C** *(límite crítico BIOS/CPU: 99–100 °C)* |
| **Tasa de disco (2 cámaras 2K)** | ~180–200 GB/día *(MPEG-4 recodificado)* | ~32–35 GB/día *(H.264 directo)* | **~32–35 GB/día (~100–250 KB/s, iowait 0–3%)** |
| **Consumo por proceso (Canaima)** | — | — | `mediamtx` ~55 MiB, 2×`ffmpeg` ~50 MiB c/u, `cloudflared` ~46 MiB, `python3` ~22 MiB, `nginx` ~5 MiB |

### Nota sobre el `load average` en la Canaima (Atom N455)
En la Canaima con Linux 6.8 es normal observar un `load average` cercano a **10–11** aunque `vmstat` y `top` muestren **54–61% de CPU inactiva** y **0–3% de espera de disco (`wa`)**. Esto se debe a una peculiaridad del controlador embebido ACPI (`GPE 0x11` en `/sys/firmware/acpi/interrupts/gpe11`), que genera ~115 interrupciones/s y mantiene hilos del kernel `kworker/*+kec_query` en estado `D` (contabilizados en la métrica de carga de Linux sin consumir CPU real ni frenar los streams).

---

## 3. Estructura de archivos en el servidor

| Ruta en el servidor | Función |
|---|---|
| `/opt/mediamtx/mediamtx` | Binario oficial `v1.22.1` (`linux_amd64`). |
| `/opt/mediamtx/mediamtx.yml` | Configuración de rutas RTSP, `ffmpeg` passthrough, HLS (`hlsSegmentDuration: 7s` / `TARGETDURATION: 8` para compatibilidad con iOS) y grabación `fMP4` (`600 mediamtx:mediamtx`). |
| `/opt/camaras-portal/portal_api.py` | API Python 3 (stdlib pura, puerto `127.0.0.1:8766`). |
| `/opt/camaras-portal/index.html` | Interfaz web responsiva (HLS nativo en Safari/iOS + `hls.js` local en Chrome/Android/PC). |
| `/opt/camaras-portal/static/hls.min.js` | Copia local de `hls.js v1.5.17`. |
| `/etc/camaras-portal/admin.json` | Hash `scrypt` de la clave de administrador y secreto de sesión (`640 root:mediamtx`). |
| `/usr/local/bin/camaras-passwd` | Utilidad CLI para cambiar la contraseña de administrador del portal. |
| `/etc/nginx/sites-available/camaras-portal` | Proxy inverso en el puerto `8765` (`/`, `/hls/`, `/recordings/`, `/api/`). |
| `/media/seguridad/videos/mediamtx/` | Grabaciones organizadas por `cam1/YYYY-MM-DD/HH-MM-SS.mp4` y `cam2/...`. |
| `/usr/local/bin/cleanup_videos.sh` | Cron (`/etc/cron.d/cleanup-videos`, cada 15 min): al llegar al **90%** de disco, borra los días más antiguos hasta bajar al **60%**. |

---

## 4. Despliegue desde cero

En [`Installation.md`](Installation.md) está la guía paso a paso completa (en inglés) y en [`deploy/`](deploy/) están todas las plantillas limpias listas para instalar con [`install.sh`](install.sh).

Resumen rápido en un servidor Ubuntu Server 24.04 limpio:

```bash
git clone https://github.com/XcarlosX20/ipcamera.git
cd ipcamera
sudo bash install.sh
```

Luego:
1. Edita `/opt/mediamtx/mediamtx.yml` con las IPs y credenciales RTSP reales de tus cámaras.
2. Configura la contraseña de administrador del portal:
   ```bash
   sudo camaras-passwd
   ```
3. Reinicia MediaMTX:
   ```bash
   sudo systemctl restart mediamtx
   ```
4. Conecta tu túnel de Cloudflare (`cloudflared`) apuntando `https://tudominio.com` → `http://localhost:8765`.

---

## 5. Operación y mantenimiento diario

- **Ver estado de los servicios:**
  ```bash
  systemctl status mediamtx camaras-portal nginx cloudflared --no-pager
  ```
- **Ver logs en tiempo real de MediaMTX:**
  ```bash
  journalctl -u mediamtx -f
  ```
- **Verificar flujos activos y bytes recibidos:**
  ```bash
  curl -s http://127.0.0.1:9997/v3/paths/list | jq '{items: [.items[] | {name, ready, tracks, bytesReceived}]}'
  ```
- **Cambiar la contraseña de administrador para borrar videos:**
  ```bash
  sudo camaras-passwd
  ```
- **Nota al migrar de hardware (cambio de disco entre PCs):** recuerda actualizar el nombre de la interfaz Ethernet/WiFi en `/etc/netplan/01-netcfg.yaml` (ej. `enp3s0` → `enp5s0`) y ejecutar `sudo netplan apply`.

---

## 6. Limitaciones conocidas

- **Sin detección de movimiento en servidor:** graba 24/7 en segmentos de 15 minutos para mantener el CPU libre en hardware de bajos recursos.
- **Sin audio:** la pista `G.711` de las Tapo se omite (`-an`) para evitar desincronización del grabador e incompatibilidad en reproductores HTML5.
- **Ancho de banda por espectador:** cada cámara 2K consume ~1.6 Mbps (~3.2 Mbps por vecino mirando ambas cámaras en vivo) sobre tu enlace de subida detrás del túnel de Cloudflare.
- **Límite RTSP de cámaras Tapo:** toleran pocas sesiones simultáneas; evita conectar otras apps/grabadores por RTSP al mismo tiempo que MediaMTX.

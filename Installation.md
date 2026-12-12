# Installation Manual: Lightweight NVR & Community Camera Portal (MediaMTX)

This manual documents the current production architecture of the **La Florida Community Video Surveillance Server** on **Ubuntu Server 24.04 LTS**, built to run smoothly on ultra-low-power hardware such as a **Canaima netbook (Intel Atom N455 @ 1.66 GHz, 2 GB RAM)** without thermal throttling or video transcoding.

> **Migration note:** This stack replaces the legacy Docker + MotionEye deployment (preserved in git history) which transcodes every frame on CPU. Switching to **MediaMTX + FFmpeg stream-copy (`-c:v copy`)** eliminates CPU video encoding, cuts daily storage use by ~5x, and reduces total RAM footprint to ~230 MiB for the camera stack.

---

## 1. Architecture Overview

1. **MediaMTX (`v1.22.1`, native `systemd` service):**
   - Maintains **1 TCP RTSP session per Tapo camera** (`cam1_raw`, `cam2_raw`) to stay within Tapo's concurrent RTSP session limit.
   - Spawns a lightweight `ffmpeg -c:v copy -an` remux loop per camera into local paths (`cam1`, `cam2`), stripping the cameras' `G.711` (`pcm_s16be`) audio track that causes timestamp drift and HTML5 playback issues, while keeping **0% video transcoding**.
   - Writes 15-minute `fMP4` segments directly to `/media/seguridad/videos/mediamtx/<cam>/<YYYY-MM-DD>/<HH-MM-SS>.mp4` with automatic 7-day retention.
   - Generates HLS `fMP4` playlists in RAM (`/dev/shm/mediamtx-hls`) using `hlsSegmentDuration: 7s` (`TARGETDURATION: 8`, aligned with Tapo 2s keyframes for smooth iOS Safari playback) on `127.0.0.1:8888`.
2. **Portal API (`camaras-portal.service`, Python 3 stdlib on `127.0.0.1:8766`):**
   - Serves public read-only camera metadata, disk summary, and recording listings by date.
   - Protects clip/day deletion behind an `scrypt`-hashed admin password (`/etc/camaras-portal/admin.json`), `HttpOnly; SameSite=Strict` signed session cookie, `X-Requested-With` CSRF guard, path-traversal/symlink validation, and failed-login rate limiting.
3. **Nginx (`nginx-light`, port `8765`):**
   - Single public entrypoint behind **Cloudflare Tunnel (`cloudflared`)**.
   - Serves the responsive web UI (`/`), local `hls.js` (`/static/`), proxies `/hls/` with relative redirects (`absolute_redirect off; port_in_redirect off;`) so HTTPS Cloudflare and Safari cookies work cleanly, serves `/recordings/` directly with `HTTP 206` range seeking, and proxies `/api/`.
4. **Automatic Disk Guard (`cleanup_videos.sh`):**
   - Cron job every 15 minutes checks filesystem usage on `/media/seguridad/videos`; if usage reaches **≥ 90%**, deletes the oldest day folders until usage drops to **≤ 60%**.

---

## 2. Verified Hardware Benchmark (2× Tapo 2K `2304×1296` @ 15 fps)

| Environment | CPU | Total RAM Used | CPU Idle (`vmstat`) | Temps | Disk Write Rate |
|---|---|---|---|---|---|
| Legacy MotionEye (Docker) on VIT P2412 | Intel Core i3-4000M | ~260+ MiB + Docker | ~3% *(1 cam only)* | 85–97 °C | ~180–200 GB/day |
| **New Stack on VIT P2412** | Intel Core i3-4000M | ~667 MiB OS total | ~75% | 42–52 °C | ~32–35 GB/day |
| **New Stack on Canaima (Letras Azules)** | **Intel Atom N455 (1C/2T @ 1.66 GHz)** | **487 MiB / 1957 MiB (0 B swap)** | **54–61% idle** | **74–77 °C** *(crit 99 °C)* | **~32–35 GB/day (~100–250 KB/s)** |

> **Canaima ACPI note:** On Linux 6.8 with this Atom N455 board, ACPI `GPE 0x11` fires ~115 interrupts/sec (`kworker/*+kec_query` in `D` state), causing Linux `load average` to show `~10–11` even while real CPU idle stays at **54–61%** and disk `iowait` is **0–3%**.

---

## 3. Automated Installation

Clone the repository and run the installer as `root`:

```bash
git clone https://github.com/XcarlosX20/ipcamera.git
cd ipcamera
sudo bash install.sh
```

The installer (`install.sh`):
1. Installs `nginx-light`, `jq`, and `ffmpeg` (`--no-install-recommends`).
2. Downloads **MediaMTX `v1.22.1`** (`linux_amd64`) to `/opt/mediamtx/mediamtx` and **`hls.js v1.5.17`** locally to `/opt/camaras-portal/static/hls.min.js`.
3. Creates the unprivileged `mediamtx` system user and `/media/seguridad/videos/mediamtx`.
4. Deploys `/opt/camaras-portal/` (`portal_api.py`, `index.html`), `/usr/local/bin/camaras-passwd`, Nginx site config on port `8765`, `systemd` units (`mediamtx.service`, `camaras-portal.service`), and `/usr/local/bin/cleanup_videos.sh` + `/etc/cron.d/cleanup-videos`.

---

## 4. Manual Configuration After Install

### 4.1. Configure Camera RTSP Credentials
Edit `/opt/mediamtx/mediamtx.yml` (mode `0600`, owner `mediamtx:mediamtx`) and replace the placeholder camera URLs in `cam1_raw` and `cam2_raw`:

```yaml
paths:
  cam1_raw:
    source: "rtsp://CAMERA_USER:CAMERA_PASS@192.168.1.50:554/stream1"
  cam2_raw:
    source: "rtsp://CAMERA_USER:CAMERA_PASS@192.168.1.51:554/stream1"
```

Start/restart the service:

```bash
sudo systemctl restart mediamtx
```

### 4.2. Set Admin Password (Required for Deleting Clips)
Neighbors can view live streams and play/download recordings without a login. Deleting clips or day folders requires signing in via the **Admin** button:

```bash
sudo camaras-passwd
```

### 4.3. Cloudflare Tunnel (`cloudflared`)
Configure your Cloudflare Zero Trust tunnel public hostname (e.g. `https://camaras.ejemplo.com`) to point to:

```text
http://localhost:8765
```

- **Cost:** $0 on the Cloudflare Free plan (standard Cloudflare Tunnel does not bill bandwidth/egress; no Cloudflare Stream or R2 required).
- **Optional Access Guard:** If you later restrict access to specific neighbors, Cloudflare Zero Trust Access Free covers up to 50 users at $0 with a hard cap (no automatic billing overages).

---

## 5. Verification & Maintenance

```bash
# Check all core services
systemctl is-active mediamtx camaras-portal nginx cloudflared

# Inspect MediaMTX active paths
curl -s http://127.0.0.1:9997/v3/paths/list | jq '{items: [.items[] | {name, ready, tracks, bytesReceived}]}'

# Test HLS playlist locally
curl -sSL -c /tmp/c.txt -b /tmp/c.txt http://127.0.0.1:8765/hls/cam1/index.m3u8

# Check recent MediaMTX logs
journalctl -u mediamtx -n 30 --no-pager
```

### Swapping Hardware (Moving the OS Disk)
If you move the Ubuntu Server SATA drive to another machine, update the Ethernet/WiFi interface names in `/etc/netplan/01-netcfg.yaml` to match `ip link` on the new board and run:

```bash
sudo netplan apply
```

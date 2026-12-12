#!/usr/bin/env bash
# Script de limpieza automática de grabaciones en localcloud (MotionEye + MediaMTX)
# Cuando el uso del disco alcanza >= 90%, elimina las carpetas/archivos más antiguos
# dentro de Camera1, Camera2, mediamtx/cam1 y mediamtx/cam2 hasta bajar a <= 60%.

set -euo pipefail

VIDEO_BASE="/media/seguridad/videos"
CAMERAS=("Camera1" "Camera2" "mediamtx/cam1" "mediamtx/cam2")
MAX_USAGE=90
TARGET_USAGE=60
LOG_TAG="cleanup_videos"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"
    logger -t "$LOG_TAG" "$*" 2>/dev/null || true
}

get_usage() {
    df --output=pcent "$VIDEO_BASE" | tail -n 1 | tr -dc '0-9'
}

if [[ "${1:-}" == "--purge-all" ]]; then
    log "Borrando todas las subcarpetas de grabaciones en $VIDEO_BASE..."
    for cam in "${CAMERAS[@]}"; do
        cam_path="$VIDEO_BASE/$cam"
        if [[ -d "$cam_path" ]]; then
            find "$cam_path" -mindepth 1 -maxdepth 1 -type d -print -exec rm -rf {} +
        fi
    done
    log "Limpieza completada. Uso actual de disco: $(get_usage)%"
    exit 0
fi

current_usage=$(get_usage)

if (( current_usage < MAX_USAGE )); then
    log "Uso de disco en ${current_usage}% (umbral: ${MAX_USAGE}%). No se requiere acción."
    exit 0
fi

log "Alerta: Uso de disco en ${current_usage}% (>= ${MAX_USAGE}%). Iniciando limpieza hasta llegar a <= ${TARGET_USAGE}%..."

# 1. Eliminar carpetas vacías primero
for cam in "${CAMERAS[@]}"; do
    cam_path="$VIDEO_BASE/$cam"
    if [[ -d "$cam_path" ]]; then
        find "$cam_path" -mindepth 1 -maxdepth 1 -type d -empty -print -delete
    fi
done

# 2. Eliminar la carpeta de día más antigua (YYYY-MM-DD) o archivos más antiguos hasta bajar a <= TARGET_USAGE
while (( $(get_usage) > TARGET_USAGE )); do
    oldest_dir=$(
        for cam in "${CAMERAS[@]}"; do
            cam_path="$VIDEO_BASE/$cam"
            [[ -d "$cam_path" ]] && find "$cam_path" -mindepth 1 -maxdepth 1 -type d -printf '%f\t%T@\t%p\n'
        done | sort -k1,1 -k2,2n | head -n 1 | cut -f3-
    )

    if [[ -z "$oldest_dir" ]]; then
        log "No quedan más subcarpetas para borrar."
        break
    fi

    total_dirs=$(
        for cam in "${CAMERAS[@]}"; do
            cam_path="$VIDEO_BASE/$cam"
            [[ -d "$cam_path" ]] && find "$cam_path" -mindepth 1 -maxdepth 1 -type d
        done | wc -l
    )

    if (( total_dirs <= 2 )); then
        oldest_files=$(find "$oldest_dir" -type f -name "*.mp4" -printf '%T@\t%p\n' | sort -n | head -n 10 | cut -f2-)
        if [[ -z "$oldest_files" ]]; then
            rm -rf "$oldest_dir"
        else
            log "Eliminando archivos más antiguos dentro de $oldest_dir..."
            while IFS= read -r f; do
                [[ -n "$f" ]] && rm -f "$f"
            done <<< "$oldest_files"
            find "$oldest_dir" -maxdepth 0 -type d -empty -delete 2>/dev/null || true
        fi
    else
        log "Eliminando carpeta más antigua: $oldest_dir"
        rm -rf "$oldest_dir"
    fi
done

log "Limpieza finalizada. Uso actual de disco: $(get_usage)%"

#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_ENV_FILE="$SCRIPT_DIR/capture_and_sync.env"

usage() {
  cat <<'EOF'
Usage:
  ./capture_and_sync.sh [--env PATH] [--target-user USER] [--target-host HOST] [--target-dir DIR]
                        [--ssh-key PATH] [--ssh-port PORT] [--capture-dir DIR]
                        [--width PX] [--height PX] [--prefix NAME]

What it does:
  1. Capture one JPEG on the Raspberry Pi with rpicam-still
  2. Sync that image back to your local machine with rsync over SSH

Recommended team workflow:
  1. Copy capture_and_sync.example.env to capture_and_sync.env on the Pi
  2. Fill in your own Mac/PC user, host, target directory, and optional SSH key
  3. Run ./capture_and_sync.sh

Examples:
  ./capture_and_sync.sh
  ./capture_and_sync.sh --env ./capture_and_sync.env
  ./capture_and_sync.sh --target-host 192.168.1.50 --target-user alice     --target-dir /Users/alice/Guardian-Rack/pi-client/sample_images
EOF
}

load_env_file() {
  local env_file="$1"
  if [[ -f "$env_file" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$env_file"
    set +a
  fi
}

ENV_FILE="$DEFAULT_ENV_FILE"
if [[ $# -ge 1 && ( "$1" == "-h" || "$1" == "--help" ) ]]; then
  usage
  exit 0
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env)
      ENV_FILE="$2"
      shift 2
      ;;
    *)
      break
      ;;
  esac
done

load_env_file "$ENV_FILE"

CAPTURE_DIR="${PI_CAPTURE_DIR:-/home/guardian/captures}"
TARGET_USER="${SYNC_TARGET_USER:-}"
TARGET_HOST="${SYNC_TARGET_HOST:-}"
TARGET_DIR="${SYNC_TARGET_DIR:-}"
SSH_KEY="${SYNC_SSH_KEY:-}"
SSH_PORT="${SYNC_SSH_PORT:-22}"
WIDTH="${CAPTURE_WIDTH:-1296}"
HEIGHT="${CAPTURE_HEIGHT:-972}"
IMAGE_PREFIX="${CAPTURE_PREFIX:-capture}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-user)
      TARGET_USER="$2"
      shift 2
      ;;
    --target-host)
      TARGET_HOST="$2"
      shift 2
      ;;
    --target-dir)
      TARGET_DIR="$2"
      shift 2
      ;;
    --ssh-key)
      SSH_KEY="$2"
      shift 2
      ;;
    --ssh-port)
      SSH_PORT="$2"
      shift 2
      ;;
    --capture-dir)
      CAPTURE_DIR="$2"
      shift 2
      ;;
    --width)
      WIDTH="$2"
      shift 2
      ;;
    --height)
      HEIGHT="$2"
      shift 2
      ;;
    --prefix)
      IMAGE_PREFIX="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ -z "$TARGET_USER" || -z "$TARGET_HOST" || -z "$TARGET_DIR" ]]; then
  echo "Missing sync target settings." >&2
  echo "Set SYNC_TARGET_USER, SYNC_TARGET_HOST, and SYNC_TARGET_DIR in capture_and_sync.env or pass them as flags." >&2
  exit 1
fi

mkdir -p "$CAPTURE_DIR"

TS=$(date +"%Y%m%d_%H%M%S")
IMAGE_PATH="$CAPTURE_DIR/${IMAGE_PREFIX}_${TS}.jpg"

SSH_CMD=(ssh -p "$SSH_PORT")
if [[ -n "$SSH_KEY" ]]; then
  SSH_CMD+=( -i "$SSH_KEY" )
fi
RSYNC_RSH=$(printf '%q ' "${SSH_CMD[@]}")

echo "[1/3] Capturing image: $IMAGE_PATH"
rpicam-still -n --width "$WIDTH" --height "$HEIGHT" -o "$IMAGE_PATH"

echo "[2/3] Syncing image to local machine..."
rsync -av -e "$RSYNC_RSH" "$IMAGE_PATH" "${TARGET_USER}@${TARGET_HOST}:${TARGET_DIR}/"

echo "[3/3] Done."
echo "Saved on Pi:    $IMAGE_PATH"
echo "Synced to host: ${TARGET_USER}@${TARGET_HOST}:${TARGET_DIR}/$(basename "$IMAGE_PATH")"

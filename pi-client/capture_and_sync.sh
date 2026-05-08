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
                        [--mock-image PATH] [--skip-sync]
                        [--backend URL] [--camera-id ID] [--zone ID]

What it does:
  1. Capture one JPEG on the Raspberry Pi with rpicam-still
  2. Sync that image back to your local machine with rsync over SSH
  3. Optional: POST that synced/local image to GuardianRack backend for local demo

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
MOCK_IMAGE="${MOCK_IMAGE_PATH:-}"
SKIP_SYNC="${SKIP_SYNC:-0}"
BACKEND_URL="${BACKEND_URL:-}"
CAMERA_ID="${CAMERA_ID:-ground_guardian}"
ZONE="${ZONE:-B}"
EVENT_TYPE="${EVENT_TYPE:-object_added}"
UMBRELLA_ID="${UMBRELLA_ID:-}"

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
    --mock-image)
      MOCK_IMAGE="$2"
      shift 2
      ;;
    --skip-sync)
      SKIP_SYNC=1
      shift
      ;;
    --backend)
      BACKEND_URL="$2"
      shift 2
      ;;
    --camera-id)
      CAMERA_ID="$2"
      shift 2
      ;;
    --zone)
      ZONE="$2"
      shift 2
      ;;
    --umbrella-id)
      UMBRELLA_ID="$2"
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

if [[ "$SKIP_SYNC" != "1" && ( -z "$TARGET_USER" || -z "$TARGET_HOST" || -z "$TARGET_DIR" ) ]]; then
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
if [[ -n "$MOCK_IMAGE" ]]; then
  cp "$MOCK_IMAGE" "$IMAGE_PATH"
else
  rpicam-still -n --width "$WIDTH" --height "$HEIGHT" -o "$IMAGE_PATH"
fi

SYNCED_PATH="$IMAGE_PATH"
if [[ "$SKIP_SYNC" != "1" ]]; then
  echo "[2/4] Syncing image to local machine..."
  if [[ "$TARGET_HOST" == "localhost" || "$TARGET_HOST" == "127.0.0.1" ]]; then
    mkdir -p "$TARGET_DIR"
    cp "$IMAGE_PATH" "$TARGET_DIR/"
  else
    rsync -av -e "$RSYNC_RSH" "$IMAGE_PATH" "${TARGET_USER}@${TARGET_HOST}:${TARGET_DIR}/"
  fi
  SYNCED_PATH="${TARGET_DIR}/$(basename "$IMAGE_PATH")"
else
  echo "[2/4] Skipping sync."
fi

if [[ -n "$BACKEND_URL" ]]; then
  echo "[3/4] Posting image to backend..."
  EVENT_ID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
  CURL_ARGS=(
    -sS -X POST "${BACKEND_URL%/}/api/pi/events"
    -F "event_id=$EVENT_ID"
    -F "node_id=$CAMERA_ID"
    -F "event_type=$EVENT_TYPE"
    -F "zone=$ZONE"
    -F "image=@$SYNCED_PATH"
  )
  if [[ -n "$UMBRELLA_ID" ]]; then
    CURL_ARGS+=( -F "umbrella_id=$UMBRELLA_ID" )
  fi
  curl "${CURL_ARGS[@]}"
  echo
else
  echo "[3/4] No backend configured; skipping POST."
fi

echo "[4/4] Done."
echo "Saved on Pi:    $IMAGE_PATH"
if [[ "$SKIP_SYNC" != "1" ]]; then
  echo "Synced to host: ${TARGET_HOST}:${TARGET_DIR}/$(basename "$IMAGE_PATH")"
fi

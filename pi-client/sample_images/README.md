Place demo images and Pi-synced capture results here.

This folder serves two purposes:
- Hand-picked demo images for local `simulate_event.py` testing
- Real photos synced back from the Raspberry Pi by `capture_and_sync.sh`

Suggested demo filenames:
- `umbrella_black.jpg`
- `umbrella_removed.jpg`
- `exit.jpg`

Auto-synced Pi captures usually look like:
- `capture_YYYYMMDD_HHMMSS.jpg`

Example simulator usage:

```bash
python simulate_event.py \
  --broker localhost \
  --port 1883 \
  --node ground_guardian \
  --event object_added \
  --umbrella-id <id> \
  --zone B \
  --image sample_images/umbrella_black.jpg
```

Example with a real Pi-synced image:

```bash
python simulate_event.py \
  --config pi-client/config.local.example.json \
  --event object_added \
  --umbrella-id <id> \
  --zone B \
  --image sample_images/capture_20260501_084016.jpg
```

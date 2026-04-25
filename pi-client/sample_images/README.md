Place demo images here for local Pi simulation.

Suggested filenames:
- `umbrella_black.jpg`
- `umbrella_removed.jpg`
- `exit.jpg`

Example:

```bash
python simulate_event.py \
  --backend http://localhost:8000 \
  --node ground_guardian \
  --event object_added \
  --umbrella-id <id> \
  --zone B \
  --image sample_images/umbrella_black.jpg
```


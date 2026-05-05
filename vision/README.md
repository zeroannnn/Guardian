# GuardianRack Vision

這個資料夾負責 umbrella detection / matching 的實驗與訓練。Backend 不直接依賴這裡的 heavy ML 套件；等模型穩定後，再透過 `backend/app/vision_adapter.py` 接回產品流程。

## 架構

```text
vision/
  pipeline.py                # 核心 ML：register 用 YOLO escalation；scan 與 inference.py 對齊單次 YOLO pass → crop → CLIP/DINO + HSV match
  adapter.py                 # 穩定 Python API：把 pipeline dataclass 轉成 JSON-safe schema
  api_models.py              # Pydantic request/response schema，backend contract 寫在這裡
  service.py                 # FastAPI vision service，讓 backend 用 HTTP 呼叫 heavy ML
  vision.py                  # legacy 輕量 API：histogram、frame diff、CLIP helper
  configs.yaml               # 本機訓練與 inference 設定
  requirements.txt           # vision + YOLO training dependencies
  clip/
    encoder.py               # CLIP image encoder，用於 Enhanced Mode matching
  dino/
    encoder.py               # DINOv2 image encoder，可作為 CLIP 的 image-to-image 替代 backend
  sam/
    masker.py                # optional foreground masking：none / grabcut / sam
  scripts/
    clip/
      inference.py           # CLIP embedding / similarity 測試
      benchmark.py           # CLIP latency benchmark
      pairwise.py            # img_converted 全部兩兩比較
      compare_crop_clip.py   # 比較 full-image CLIP vs YOLO-crop + CLIP
      e2e_test.py            # 走 adapter 的本機端到端 smoke test
    yolo/
      train.py               # 本機 YOLO training
      inference.py           # 本機 YOLO inference
      merge_results.py       # 合併 YOLO results.csv / results.png
      upload_weights_and_train.sh
    download/
      openimages_umbrella.py
      coco_umbrella.py
      build_mixed_dataset.py
    utils/
      convert_heic.py        # HEIC → JPEG 轉換工具
  kaggle/
    train.py                 # Kaggle YOLO training
    kernel-metadata.example.json
  datasets/
    openimages_umbrella/
    coco_umbrella/
    mixed_umbrella/
  artifacts/                 # 本機保留的 model/metrics，git ignored
```

## Placeholder API

`vision.py` 提供 backend / pi-client 可以先串接的 baseline：

```python
from vision import extract_feature, compare_images, detect_frame_difference, clip_similarity

feature = extract_feature("umbrella.jpg")
score = compare_images("phone.jpg", "pi_crop.jpg")
diff = detect_frame_difference("before.jpg", "after.jpg")
clip_score = clip_similarity("phone.jpg", "pi_crop.jpg")
```

`compare_images` 是輕量 histogram baseline；`clip_similarity` 是 Enhanced Mode 的 cross-view matching baseline。CLIP 可以比較手機近照與 Pi crop。Plan A 已加 TTA + HSV histogram fusion + detection escalation；正式 threshold 是 0.55（來自 `vision/scripts/clip/calibrate_threshold.py` 校準）。仍未 fine-tune；rationale + 數字依據詳見 [`docs/research-umbrella-cv-best-practices.md`](../docs/research-umbrella-cv-best-practices.md)。

## Vision Pipeline API

目前正式整合點是 `adapter.py` / `service.py`，不是直接讓 backend import `pipeline.py`。

```text
Backend
  ↓ HTTP or local adapter call
vision/service.py
  ↓
vision/adapter.py
  ↓
vision/pipeline.py
  ↓
YOLO + optional mask + CLIP/DINO
```

原則：

- `pipeline.py` 保留 ML implementation details：YOLO、CLIP、PIL image、dataclass。
- `adapter.py` 是 Python 呼叫介面，回傳 Pydantic response object / JSON-safe dict。
- `service.py` 是 FastAPI HTTP 介面，讓 backend 可以獨立呼叫 vision service，不需要啟動時載入 Ultralytics / Torch。
- `api_models.py` 定義 backend contract。之後欄位要改，優先改這裡和 adapter，不要讓 backend 直接依賴 pipeline dataclass。

### Python Adapter

本機或 backend 若選擇直接呼叫 Python adapter：

```python
from vision.adapter import identify_image, register_image, scan_image

reg = register_image("uploads/phone_photos/user_a.jpg")
# reg.embedding (512-d, TTA-averaged), reg.hsv_histogram (1024-d)
gallery = {"umbrella_abc": reg.embedding}
gallery_features = {
    "umbrella_abc": {
        "embedding": reg.embedding,
        "hsv_histogram": reg.hsv_histogram,
    },
}

scan = scan_image("uploads/pi_events/frame.jpg")
identified = identify_image(
    "uploads/pi_events/frame.jpg", gallery,
    threshold=0.55, gallery_features=gallery_features,
)
```

`register_image(...)` 回傳手機照片的 umbrella embedding **和** 1024-d HSV histogram，backend 應一起存進 DB。預設 strict 模式；YOLO 完全沒抓到傘時會回 HTTP 422 + `"No umbrella detected..."` detail，backend 應翻成 400 讓使用者重拍。

`identify_image(...)` 接收 Pi scene image 和 DB gallery。`gallery_features` 是 optional：當 CLIP cosine 落在 ambiguity band `[0.45, 0.70]` 時，會用 fused score `0.7×CLIP + 0.3×HSV` 做 tie-break；不傳則退回純 CLIP cosine。Plan A constants + ambiguity band 來源見 [`docs/research-umbrella-cv-best-practices.md`](../docs/research-umbrella-cv-best-practices.md)。

### FastAPI Service

啟動 vision service：

```bash
uvicorn vision.service:app --host 0.0.0.0 --port 8001
```

Health check：

```bash
curl http://localhost:8001/health
```

註冊手機照片：

```bash
curl -X POST http://localhost:8001/vision/register \
  -H 'Content-Type: application/json' \
  -d '{"image_path":"vision/img_converted/IMG_7590.jpg"}'
```

掃描 Pi scene：

```bash
curl -X POST http://localhost:8001/vision/scan \
  -H 'Content-Type: application/json' \
  -d '{"image_path":"vision/img_converted/IMG_7591.jpg"}'
```

掃描並比對 backend gallery（純 CLIP cosine 路徑）：

```bash
curl -X POST http://localhost:8001/vision/identify \
  -H 'Content-Type: application/json' \
  -d '{
    "image_path":"vision/img_converted/IMG_7591.jpg",
    "gallery":{"umbrella_abc":[0.01, -0.02]},
    "threshold":0.55
  }'
```

帶 HSV histogram 觸發 fused match（Plan A，建議路徑）：

```bash
curl -X POST http://localhost:8001/vision/identify \
  -H 'Content-Type: application/json' \
  -d '{
    "image_path":"vision/img_converted/IMG_7591.jpg",
    "gallery":{"umbrella_abc":[0.01, -0.02]},
    "gallery_features":{
      "umbrella_abc":{
        "embedding":[0.01, -0.02],
        "hsv_histogram":[0.001, 0.002]
      }
    },
    "threshold":0.55
  }'
```

實際 backend 串接時，`gallery` 與 `gallery_features` 都來自 DB 裡每把 registered umbrella 的 `features.{phone_embedding, phone_hsv_histogram}`，不是手寫範例。

### Backend Integration Point

Backend 目前的 `backend/app/vision_adapter.py` 可以改成兩種方式之一：

1. HTTP call `vision/service.py`：推薦。backend 不需要安裝 Torch / Ultralytics，只要送 image path 或未來的 S3-localized path 給 vision service。
2. 直接 import `vision.adapter`：開發期簡單，但 backend 啟動會載入 heavy ML dependencies。

建議正式流程：

```text
user uploads phone photo
  -> backend stores image
  -> backend calls POST /vision/register
  -> backend stores returned embedding in umbrella.features / owner_embedding

Pi uploads scene image or event image
  -> backend stores image
  -> backend loads active umbrella embeddings from DB as gallery
  -> backend calls POST /vision/identify
  -> backend updates umbrella status / event association based on best_match_id
```

目前 service 只吃本機 `image_path`。如果之後圖片放 S3，建議 backend 先把 S3 object 下載或掛載成 vision service 可讀的 local path，再呼叫 service；不要讓 Pi 直接呼叫 ML。

Detection policy：

- `register(...)` 會在 YOLO 640/conf 預設偵測失敗時啟用 high-res + augment retry，因為手機註冊照通常只有一把傘，救回漏偵測很有價值。
- `scan(...)` / `identify(...)` 不啟用 high-res retry，刻意與 `vision/scripts/yolo/inference.py` 對齊，只跑 `configs.yaml` 的 `yolo.inference.{conf,imgsz}`。原因是 Pi scene 背景複雜，high-res + augment 容易產生巨大 false-positive bbox，污染後面的 embedding similarity。

## Dataset

目前主要訓練資料是 `mixed_umbrella`，由 Open Images + COCO 合併成 YOLO 格式：

```text
Total images: 9,881
Train images: 7,891
Val images: 1,990
Positive umbrella images: 6,881
Negative no-umbrella images: 3,000
Umbrella boxes: 17,794
Class: umbrella
```

重新產生資料：

```bash
python vision/scripts/download/openimages_umbrella.py --clean --include-train --train-candidates 10000 --limit 10000 --workers 32
python vision/scripts/download/coco_umbrella.py --clean --workers 32 --negative-limit 3000
python vision/scripts/download/build_mixed_dataset.py
```

目前資料仍有 domain mismatch：公開資料偏一般街景/生活場景，不是圖書館門口地上一堆折疊傘。正式成果仍需要補真實場景資料與標註。

## Training

本機訓練參數集中在 `vision/configs.yaml`，使用直接 profile mapping。

### Setup

安裝 vision 相關依賴：

```bash
pip install -r vision/requirements.txt
```

### Config Profiles

`configs.yaml` 目前只給本機 script 使用：

- `smoke`：CPU 快速測試，確認 dataset path、YOLO dependency、output folder 都能跑。
- `local`：本機 baseline training。
- `continue_local`：從本機保留的 `last.pt` 做 fine-tune，適合下載 Kaggle 權重後繼續試。

Kaggle 不讀 `configs.yaml`。Kaggle 參數直接寫在 `vision/kaggle/train.py`，避免本機路徑與 Kaggle input path 混在一起。

### Local Training

Smoke test：

```bash
python vision/scripts/yolo/train.py smoke
```

本機 baseline：

```bash
python vision/scripts/yolo/train.py local
```

從既有權重繼續 fine-tune：

```bash
python vision/scripts/yolo/train.py continue_local
```

`continue_local` 目前從 `vision/artifacts/yolo11s-kaggle-latest/best.pt` 開始做 fine-tune，不是精確恢復同一個 optimizer/scheduler state。

### Kaggle Training

Kaggle 有獨立的短 script：`vision/kaggle/train.py`。它只處理 Kaggle dataset path、T4 training 和 output generation，不讀本機 `configs.yaml`。

第一次使用前，先建立自己的 Kaggle metadata：

```bash
cp vision/kaggle/kernel-metadata.example.json vision/kaggle/kernel-metadata.json
```

接著把 `<your-kaggle-username>` 和 `dataset_sources` 改成自己的 Kaggle username / dataset slug。真正的 `kernel-metadata.json` 不會 commit，因為它是個人 Kaggle 設定。

推 Kaggle：

```bash
KAGGLE_CONFIG_DIR=.kaggle_runtime .venv/bin/kaggle kernels push -p vision/kaggle --accelerator NvidiaTeslaT4
```

下載 Kaggle output：

```bash
KAGGLE_CONFIG_DIR=.kaggle_runtime .venv/bin/kaggle kernels output gtcoding/guardianrack-yolo-umbrella-baseline -p vision/runs/kaggle --force
```

### Continue Training On Kaggle

上傳最新 `last.pt` 並立刻開始 Kaggle 繼續訓練：

```bash
vision/scripts/yolo/upload_weights_and_train.sh
```

這個 script 會把 `vision/artifacts/yolo11s-kaggle-latest/best.pt` 上傳或更新成 Kaggle Dataset：

```text
gtcoding/guardianrack-yolo-weights
```

Kaggle script 如果看到下面這個檔案，就會用 `resume=True` 繼續訓練；沒有就從 `yolo11s.pt` 開始。

```text
/kaggle/input/guardianrack-yolo-weights/last.pt
```

`resume=True` 時，`epochs: 90` 代表訓練到第 90 epoch。如果 checkpoint 已經跑完 60 epochs，下一次會接著跑第 61 到第 90。若只是把 `model` 指到 `.pt` 但不開 `resume=True`，那會是新的 fine-tune run，`epochs: 90` 會再跑 90 個新 epochs。

### Preserve Artifacts

Kaggle output 會下載到 `vision/runs/kaggle/`。值得保留的 `best.pt`、`last.pt`、`results.csv`、`results.png` 再手動整理到 `vision/artifacts/<run-name>/`。

### Merge Curves

舊的 `results.csv` / curve 圖不會自動併到新 run 的曲線裡。上傳 script 會一起保留舊的 `results.csv/results.png` 到 weights dataset，方便之後手動比較或合併。

合併多次 YOLO run 的 curve：

```bash
python vision/scripts/yolo/merge_results.py \
  vision/artifacts/yolo11s-kaggle-latest-merged \
  vision/artifacts/yolo11s-kaggle-latest/results.csv \
  vision/runs/kaggle/runs/guardianrack_umbrella_mixed/results.csv
```

輸出：

```text
results.csv
results.png
```

`results.png` 會重畫成類似 Ultralytics YOLO 自動產生的 10 格 summary 圖。

### Validation Metrics

主要看這幾個欄位：

- `metrics/precision(B)`：模型說「這是雨傘」時，有多少比例是真的雨傘。太低代表誤報多。
- `metrics/recall(B)`：真實雨傘裡有多少被抓到。太低代表漏抓多。
- `metrics/mAP50(B)`：IoU 0.5 下的偵測品質，適合先看 baseline 是否有學到。
- `metrics/mAP50-95(B)`：更嚴格的平均偵測品質，比 `mAP50` 更能反映 bbox 準不準。
- `train/*_loss` 和 `val/*_loss`：應該大致下降；如果 train loss 降但 val metric 停滯或變差，通常是 overfit 或資料 domain 不夠。

GuardianRack 最終比較重視 recall 和真實場景表現，因為漏抓地上的傘會直接影響保護流程。公開資料上的分數只能當 baseline，不能代表圖書館入口場景已經完成。

## Inference

本機 inference 使用 `configs.yaml` 的 `inference` profile：

```bash
python vision/scripts/yolo/inference.py
```

可指定 confidence threshold：

```bash
python vision/scripts/yolo/inference.py 0.4
```

預設讀取 `vision/img_converted/` 的圖片，輸出到 `vision/runs/inference/`。

如果有 HEIC 格式的測試圖片（例如 iPhone 拍的），先轉換：

```bash
python vision/scripts/utils/convert_heic.py
```

這會把 `vision/img/` 下的 `.HEIC` 檔轉成 `vision/img_converted/` 的 `.jpg`。

### CLIP Matching

Enhanced Mode 會比較 user phone photo 和 Pi scene crop。現在使用 pretrained CLIP ViT-B/32 做 baseline，不需要 paired dataset 就能先跑 cross-view similarity：

```bash
python vision/scripts/clip/inference.py phone.jpg pi_crop.jpg
```

輸出會包含每張圖的 embedding 維度與兩張圖的 cosine similarity。這不是最終 re-id model，只是可運作的 semantic similarity baseline；同色同款雨傘仍可能混淆。

第一次執行會下載 pretrained CLIP weights；之後本機或 Kaggle cache 有權重時就不需要重新下載。

若要分開量 model load time 和 warm inference time：

```bash
python vision/scripts/clip/benchmark.py phone.jpg pi_crop.jpg
```

比較 full-image CLIP 和 YOLO-crop + CLIP：

```bash
python vision/scripts/clip/compare_crop_clip.py
```

跑一個接近 backend contract 的本機端到端測試：

```bash
python vision/scripts/clip/e2e_test.py
```

## Current Model

目前最新模型是 YOLO11s，在 Kaggle T4 x2 上訓練 90 epochs。

Artifact 位置：`vision/artifacts/yolo11s-kaggle-latest/`。

### v11s vs v8n Metrics

| Metric | YOLOv8n (舊) | YOLO11s (新) | 改善 |
| --- | --- | --- | --- |
| Precision | 0.623 | 0.694 | +7.1% |
| Recall | 0.501 | 0.602 | +10.1% |
| mAP50 | 0.549 | 0.643 | +9.4% |
| mAP50-95 | 0.343 | 0.415 | +7.2% |

v8n 數字取自 epoch 90 final；v11s 數字取自 best epoch（Ultralytics 自動存的 best.pt）。

### 觀察

- Recall 從 0.50 提升到 0.60 是最重要的改善。GuardianRack 重視 recall，漏抓地上的傘 = 保護失效。
- v11s 在 epoch ~58 之後出現 overfitting（val loss 上升，mAP 微降）。best.pt 是 peak 附近的 checkpoint。
- 目前瓶頸在 domain gap（公開資料 vs 圖書館場景），不在模型大小。補真實場景資料的效果會比換更大模型好。
- v11s 是 CPU inference 的甜蜜點（~100-200ms/張），往上 v11m/v11l 延遲翻倍但 mAP 提升有限。

## 下一步

- 補真實 GuardianRack 場景資料：圖書館入口、地上折疊傘、不同光線、遮擋、多人經過。
- 已加 [`vision/scripts/clip/calibrate_threshold.py`](scripts/clip/calibrate_threshold.py) 從 CSV pair 校 threshold；持續補真實 deployment data 校第二輪。
- ✅ 已完成：`backend/app/vision_adapter.py` 透過 httpx 呼叫 `vision/service.py`，並支援 `gallery_features` 帶 HSV histogram。
- ✅ 已完成：`vision/service.py` FastAPI vision service。
- 評估 ONNX Runtime export 以降低 CPU inference 延遲。
- v1.6 候選：DINOv2 ViT-B/14 swap（+8–10 absolute Top-1 預期）、Grounding DINO 文字 prompt fallback 偵測、SAM2 foreground mask。詳見 [`docs/research-umbrella-cv-best-practices.md`](../docs/research-umbrella-cv-best-practices.md) §5 Plan B。

## 原則

- `scripts/yolo/train.py` 只負責本機 training。
- `kaggle/train.py` 只負責 Kaggle training。
- `configs.yaml` 只放本機 training profiles。
- `README.md` 是 `vision/` 唯一 Markdown 文件。
- 不 commit 大型 dataset images、cache、raw runs、model weights。
- 不讓 backend 啟動依賴 Ultralytics、Torch、OpenCV 這類 heavy packages。

### DINO / SAM Extension

v1.6 的 CV 強化不改 Backend API，而是在 `pipeline.py` 內部切換 encoder / masker：

```text
YOLO detect
  -> crop with padding
  -> optional foreground mask: none | grabcut | sam
  -> embedding backend: clip | dino
  -> HSV histogram
  -> fused gallery matching
```

設計原則：

- `vision/dino/encoder.py` 的 public interface 對齊 `ClipEncoder`：`encode(...)`、`encode_batch(...)`、`similarity(...)`。
- `vision/sam/masker.py` 提供 `ForegroundMasker`，目前支援 `none`、`grabcut`、`sam` 三種 backend。
- Backend 仍只看 `embedding`、`hsv_histogram`、`model_version`，不需要知道內部是 CLIP 還是 DINO。
- CLIP embedding 和 DINO embedding 不能混在同一個 gallery 裡。切換到 DINO 後，舊 registration embedding 要重新產生，或 backend 必須用 `model_version` 過濾 gallery。

在 `vision/configs.yaml` 可加入或調整：

```yaml
embedding:
  backend: clip   # clip | dino

dino:
  inference:
    model: facebook/dinov2-base
    weights: null
    local_files_only: true

masking:
  backend: none   # none | grabcut | sam
  sam_checkpoint: null
  sam_model_type: vit_b
  background: white
```

建議落地順序：先切 `embedding.backend=dino` 重新跑 `e2e_test.py` 和 `calibrate_threshold.py`；確認分數分布後，再嘗試 `masking.backend=grabcut`。SAM 需要額外 checkpoint 和 `segment-anything`，目前只建議 benchmark/debug 使用，不建議預設打開。

### Model Download / Cache

如果沒有本機 pretrained weights：

- CLIP：`open_clip` 第一次會自動下載 pretrained weights，之後走 torch / Hugging Face cache。
- DINOv2：`transformers` 第一次會自動下載 `facebook/dinov2-base`，預設放在 Hugging Face cache。
- YOLO：如果 `configs.yaml` 指到 local `best.pt`，就不會下載；如果改成 `yolo11s.pt`，Ultralytics 會自動下載到本機 cache。
- SAM：不會自動幫你生 checkpoint。`masking.backend=sam` 需要安裝 `segment-anything` 並在 `configs.yaml` 設定 `sam_checkpoint`。

常見 cache 位置：

```text
~/.cache/huggingface/
~/.cache/torch/
~/.cache/ultralytics/
```

### Benchmark

`vision/benchmark.py` 可以比較 CLIP / DINO、none / grabcut / sam masking，以及 register / scan / identify runtime。

預設值集中在 `vision/configs.yaml` 的 `benchmark` 區塊。預設只跑 `clip + none`，避免 DINO/SAM 在沒有 cache/checkpoint 或 CPU 太慢時讓基本 benchmark 失敗。預設使用 `vision/img_converted/*.jpg` 前兩張圖，並讀取同一份 YOLO `conf/imgsz/weights` 設定，避免 benchmark 和 YOLO inference script 條件不一致：

```bash
python vision/benchmark.py
```

覆寫 YOLO inference 條件：

```bash
python vision/benchmark.py --yolo-conf 0.20 --yolo-imgsz 640
```

指定 phone registration image 和 Pi scene image：

```bash
python vision/benchmark.py \
  --phone vision/img_converted/phone.jpg \
  --scene vision/img_converted/scene.jpg
```

明確比較 CLIP vs DINO、crop -> embedding vs crop -> grabcut -> embedding：

```bash
python vision/benchmark.py \
  --phone vision/img_converted/phone.jpg \
  --scene vision/img_converted/scene.jpg \
  --backends clip dino \
  --masks none grabcut \
  --repeat 3
```

測已知同傘 / 不同傘 pair：

```bash
python vision/benchmark.py \
  --same-pair vision/img_converted/phone.jpg vision/img_converted/same_scene.jpg \
  --diff-pair vision/img_converted/phone.jpg vision/img_converted/different_scene.jpg \
  --backends clip dino \
  --masks none grabcut
```

如果要測 SAM：

```bash
python vision/benchmark.py \
  --phone vision/img_converted/phone.jpg \
  --scene vision/img_converted/scene.jpg \
  --masks sam
```

但你必須先在 `configs.yaml` 設定：

```yaml
masking:
  backend: sam
  sam_checkpoint: path/to/sam_vit_b.pth
  sam_model_type: vit_b
```

目前 SAM 是 experimental。它會在原圖上使用 YOLO bbox prompt，再把 mask crop 回 padded crop；如果 YOLO bbox 本身包含手、牆、椅子或另一把傘，SAM 仍可能把這些內容一起保留。CPU 上 SAM 約秒級延遲，適合 debug，不適合 local MVP 預設路徑。

DINO 預設 `local_files_only: true`，避免離線環境卡在 Hugging Face HEAD request。第一次要下載 `facebook/dinov2-base` 時，把它暫時改成 `false`，下載完成後再改回 `true`；也可以把 `dino.inference.model` 指到 local model directory。

Benchmark 輸出的欄位：

```text
load      model 載入時間，第一次可能包含下載時間
register  phone image -> detection/crop/embedding/hsv
scan      Pi scene -> all detected umbrellas + embeddings
identify  Pi scene + one-item gallery -> matching result
same      optional known-same pair similarity
diff      optional known-different pair similarity
gap       same - diff，越大越好
```

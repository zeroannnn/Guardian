# GuardianRack Vision

這個資料夾負責 umbrella detection / matching 的實驗與訓練。Backend 不直接依賴這裡的 heavy ML 套件；等模型穩定後，再透過 `backend/app/vision_adapter.py` 接回產品流程。

## 架構

```text
vision/
  vision.py                  # 輕量 API：feature、similarity、frame diff、CLIP embedding
  configs.yaml               # 唯一訓練設定檔
  requirements.txt           # vision + YOLO training dependencies
  clip/
    encoder.py               # CLIP image encoder，用於 Enhanced Mode matching
  scripts/
    clip/
      inference.py           # CLIP embedding / similarity 測試
      benchmark.py           # CLIP latency benchmark
      pairwise.py            # img_converted 全部兩兩比較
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

`compare_images` 是輕量 histogram baseline；`clip_similarity` 是 Enhanced Mode 的 cross-view matching baseline。CLIP 可以比較手機近照與 Pi crop，但目前還沒有 fine-tune，也還沒有正式 threshold。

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
- 用實際 phone photo / Pi crop 測 CLIP similarity threshold，支援 enhanced multi-modal protection。
- 定義輸出格式：bounding box、confidence、feature、similarity、event metadata，讓 backend 可以穩定存入 DB。
- 建立 vision inference service，讓 backend 可以呼叫 YOLO detection + embedding matching。
- 評估 ONNX Runtime export 以降低 CPU inference 延遲。

## 原則

- `scripts/yolo/train.py` 只負責本機 training。
- `kaggle/train.py` 只負責 Kaggle training。
- `configs.yaml` 只放本機 training profiles。
- `README.md` 是 `vision/` 唯一 Markdown 文件。
- 不 commit 大型 dataset images、cache、raw runs、model weights。
- 不讓 backend 啟動依賴 Ultralytics、Torch、OpenCV 這類 heavy packages。

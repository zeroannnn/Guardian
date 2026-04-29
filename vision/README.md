# GuardianRack Vision

這個資料夾負責 umbrella detection / matching 的實驗與訓練。Backend 不直接依賴這裡的 heavy ML 套件；等模型穩定後，再透過 `backend/app/vision_adapter.py` 接回產品流程。

## 架構

```text
vision/
  vision.py                  # 輕量 placeholder API：feature、similarity、frame diff
  configs.yaml               # 唯一訓練設定檔
  requirements.txt           # vision + YOLO training dependencies
  scripts/
    download_openimages_umbrella.py
    download_coco_umbrella.py
    build_mixed_umbrella_dataset.py
    train.py                 # 本機 YOLO training
  kaggle/
    train.py                 # Kaggle YOLO smoke training
    kernel-metadata.example.json
  datasets/
    openimages_umbrella/
    coco_umbrella/
    mixed_umbrella/
  artifacts/                 # 本機保留的 model/metrics，git ignored
```

## Placeholder API

目前 `vision.py` 只提供可替換的 baseline：

```python
from vision import extract_feature, compare_images, detect_frame_difference

feature = extract_feature("umbrella.jpg")
score = compare_images("phone.jpg", "pi_crop.jpg")
diff = detect_frame_difference("before.jpg", "after.jpg")
```

這些 function 先讓 backend / pi-client 可以串接，之後可替換成 YOLO、embedding model、tracking 或 multi-modal matching。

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
python vision/scripts/download_openimages_umbrella.py --clean --include-train --train-candidates 10000 --limit 10000 --workers 32
python vision/scripts/download_coco_umbrella.py --clean --workers 32 --negative-limit 3000
python vision/scripts/build_mixed_umbrella_dataset.py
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
python vision/scripts/train.py smoke
```

本機 baseline：

```bash
python vision/scripts/train.py local
```

從既有權重繼續 fine-tune：

```bash
python vision/scripts/train.py continue_local
```

`continue_local` 目前從 `vision/artifacts/yolov8n-kaggle-latest/last.pt` 開始。這是 fine-tune，不是精確恢復同一個 optimizer/scheduler state。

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
vision/scripts/upload_weights_and_train.sh
```

這個 script 會把 `vision/artifacts/yolov8n-kaggle-latest/last.pt` 上傳或更新成 Kaggle Dataset：

```text
gtcoding/guardianrack-yolo-weights
```

Kaggle script 如果看到下面這個檔案，就會用 `resume=True` 繼續訓練；沒有就從 `yolov8n.pt` 開始。

```text
/kaggle/input/guardianrack-yolo-weights/last.pt
```

`resume=True` 時，`epochs: 60` 代表訓練到第 60 epoch。如果 checkpoint 已經跑完 30 epochs，下一次會接著跑第 31 到第 60。若只是把 `model` 指到 `.pt` 但不開 `resume=True`，那會是新的 fine-tune run，`epochs: 60` 會再跑 60 個新 epochs。

### Preserve Artifacts

Kaggle output 會下載到 `vision/runs/kaggle/`。值得保留的 `best.pt`、`last.pt`、`results.csv`、`results.png` 再手動整理到 `vision/artifacts/<run-name>/`。

### Merge Curves

舊的 `results.csv` / curve 圖不會自動併到新 run 的曲線裡。上傳 script 會一起保留舊的 `results.csv/results.png` 到 weights dataset，方便之後手動比較或合併。

合併多次 YOLO run 的 curve：

```bash
python vision/scripts/merge_results.py \
  vision/artifacts/yolov8n-kaggle-latest-merged \
  vision/artifacts/yolov8n-kaggle-latest/results.csv \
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

## 下一步

- 補真實 GuardianRack 場景資料：圖書館入口、地上折疊傘、不同光線、遮擋、多人經過。
- 訓練更長 epochs，並比較 YOLOv8n / YOLOv8s / YOLO11n 等 baseline。
- 做 Pi inference benchmark，確認 Raspberry Pi 4 上的 FPS、延遲和可接受解析度。
- 實作 phone photo 與 Pi crop 的 matching feature，支援 enhanced multi-modal protection。
- 定義輸出格式：bounding box、confidence、feature、similarity、event metadata，讓 backend 可以穩定存入 DB。

## 原則

- `scripts/train.py` 只負責本機 training。
- `kaggle/train.py` 只負責 Kaggle training。
- `configs.yaml` 只放本機 training profiles。
- `README.md` 是 `vision/` 唯一 Markdown 文件。
- 不 commit 大型 dataset images、cache、raw runs、model weights。
- 不讓 backend 啟動依賴 Ultralytics、Torch、OpenCV 這類 heavy packages。

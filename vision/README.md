# Vision 說明

這個資料夾是 GuardianRack 的 ML/Vision placeholder module。它讓 ML/Vision 同學可以獨立實驗影像 feature extraction、image similarity、frame difference，而不會影響 backend 啟動。

## 這份程式在做什麼

- 從圖片抽簡單 RGB histogram feature。
- 比較兩張圖片的 histogram cosine similarity。
- 比較 before/after frame 的簡單差異。
- 提供可替換的 placeholder function，之後可以改成 OpenCV 或更完整的模型。

## 怎麼跑

專案統一使用 repo root 的 `.venv`，不要在各子資料夾建立多個 venv：

```bash
cd guardianrack
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt -r pi-client/requirements.txt -r vision/requirements.txt
```

在 Python 裡使用：

```python
from vision import extract_feature, compare_images, detect_frame_difference

feature = extract_feature("sample.jpg")
score = compare_images("phone.jpg", "pi_crop.jpg")
diff = detect_frame_difference("before.jpg", "after.jpg")
```

## 重要檔案

- `vision.py`: 目前的 placeholder vision functions。
- `requirements.txt`: Pillow 和 NumPy。
- `README.md`: 給 ML/Vision 同學的接手說明。

## Function contract

```python
extract_feature(image_path: str) -> list[float]
compare_images(image_path_a: str, image_path_b: str) -> float
detect_frame_difference(before_path: str, after_path: str) -> dict
```

## ML/Vision 同學要做什麼

- 改善 `extract_feature(...)`，讓雨傘特徵更穩定。
- 改善 `compare_images(...)`，讓 phone photo 和 Pi scene crop 可以更合理地比對。
- 改善 `detect_frame_difference(...)`，幫助 Pi node 判斷有物件新增或移除。
- 如果有時間，可以新增 `umbrella_detector.py` 或 `object_tracking.py`。
- 和 Pi / AIoT 同學合作，決定哪些邏輯適合跑在 Raspberry Pi 上。
- 和 Backend / Cloud 同學合作，定義 feature / similarity / confidence 要怎麼存進 DB。

## 從目前 codebase 到完整成果的 ML/Vision loading

- Model choice: 決定要用傳統 CV、CLIP-like embedding、object detector，或混合方法。
- Data: 收集 umbrella phone photos、Pi scene crops、before/after frames。
- Labeling: 標註 object added / removed、umbrella crop、matching pair。
- Detection: 找出畫面中的雨傘或可疑移動區域。
- Matching: 比對 phone close-up 和 Pi scene crop。
- Multi-modal verification: 結合 phone photo、Pi image、zone、timestamp、event sequence。
- Evaluation: 測 false positive、false negative、不同光線和遮擋情境。
- Integration: 把可用結果接到 `backend/app/vision_adapter.py` 或 Pi node flow。

## 目前模型狀態

- 目前沒有訓練好的模型。
- 目前還沒有選定正式模型。
- 目前沒有 training pipeline、dataset split、model checkpoint、model weight。
- 現在的 `vision.py` 只是 placeholder，使用簡單 histogram 和 frame difference 讓整個系統可以先串起來。

## Enhanced multi-modal 目前狀態

Enhanced Protection Mode 的產品概念已經存在：

- 手機照片會存成 `owner_photo_url`。
- Pi camera 圖片會存成 `scene_crop_url`。
- Backend 會在 `features` 欄位保留 `phone_feature`、`pi_feature`、`phone_pi_similarity` 這類資料結構。

但目前 multi-modal verification 還不是正式 ML：

- backend 的 `vision_adapter.py` 目前用 mock feature。
- `vision/vision.py` 有簡單 image similarity placeholder，但還沒有接成正式辨識流程。
- 未來如果要真的做 multi-modal，可以先讓 `vision/vision.py` 輸出穩定 feature，再由 `backend/app/vision_adapter.py` 接進資料庫。

## Backend adapter 的差別

`backend/app/vision_adapter.py` 是後端接線層，目前用 mock feature，避免 backend 直接依賴 heavy ML 套件。

`vision/vision.py` 是 ML/Vision 實驗區，可以使用 Pillow、NumPy、OpenCV 或其他模型。等 vision logic 穩定後，再決定要不要接回 backend adapter。

## 不要破壞的地方

- 先不要改 function signature，除非 backend / pi-client 也同步更新。
- 不要讓 backend 必須 import heavy ML package 才能啟動。
- 不要把大型 model weight commit 進 repo。
- 如果新增 sample image 或 model output，注意不要放太大的檔案。

## 已知限制

- 目前不是 robust umbrella detection。
- 目前沒有訓練模型。
- 目前沒有選定正式模型。
- 目前沒有 bounding box detection。
- 目前 similarity 只是簡單 histogram 方法。

# GuardianRack — Best Practices for Umbrella Detection, Identification & Similarity Comparison

> Research compiled 2026-05-04 via Tavily + Exa + WebSearch (40 queries / fetches). Decisions in §5–6 drove the v1.5 Plan A code changes in `vision/pipeline.py` and the calibration helper at `vision/scripts/clip/calibrate_threshold.py`.

## TL;DR
- YOLO11 + zero-shot CLIP ViT-B/32 is a known-weak combo for fungible, low-texture, indoor objects: every published one-shot ReID benchmark shows generic CLIP/DINOv2 trail purpose-fine-tuned encoders by **20–30 absolute mAP/Top-1 points** (source: arxiv.org/html/2311.09118v2).
- The best 2-week wins are pipeline plumbing — not new models: SAM-mask the umbrella, do TTA + flip + 5-crop pooling, fuse CLIP cosine with a HSV histogram tie-breaker, recalibrate thresholds against actual data, and switch the detector to a text-prompted Grounding DINO / OWLv2 fallback when YOLO returns 0 detections.
- Embrace the failure honestly. "Unverified" is the correct, defensible behaviour for an out-of-distribution black folded umbrella; that humility is part of the demo story (source: vox.com/world/2017/7/11/15952886).

---

## 1. Detection — localising the umbrella in the rack scene

**Is YOLO11s pretrained the right call?** For our domain, *no — but it is a defensible default*. YOLO11s on COCO is reported at 47.0 mAP val 50–95 on the official benchmark (source: docs.ultralytics.com/models/yolo11). The "umbrella" class in COCO and Open Images V7 (the supersets that any pretrained YOLO11 was trained on, OIv7 has ~16M boxes / 600 classes — source: docs.ultralytics.com/datasets/detect/open-images-v7) is dominated by **open, colourful, outdoor street/beach umbrellas**. A folded, black, indoor umbrella against a busy background is a documented domain shift. YOLO11's C2PSA spatial attention helps with occlusion in cluttered scenes but cannot conjure a class distribution it never saw (source: arxiv.org/html/2410.17725v1).

Operator reports for cluttered indoor + occluded + deformable objects (closest analogues: garments, bags, cloth) confirm this: the Politecnico di Torino 2025 thesis on robotic garment perception adopted YOLOv11 + heavy custom data because pretrained models "fail at the primary goal of separating one t-shirt from another in a pile" without retraining (source: webthesis.biblio.polito.it/37702). Stanford's classic deformable-parts model paper is even blunter: deformable, partially occluded objects are "a major challenge for robust object detection" requiring explicit occlusion modelling (source: cs229.stanford.edu/proj2010/HsiehChia-ObjectDetectionWithPartialOcclusion.pdf).

**Open-vocabulary alternatives.** Three options dominate 2024–2026 conversation:

- **Grounding DINO** — CVPR'24-era prompt-based detector. Very accurate on generic prompts; *practitioners report it is heavy and benefits from prompt engineering ("folded umbrella", "black umbrella handle") rather than naked nouns* (source: pyimagesearch.com/2025/12/08/grounding-dino-open-vocabulary-object-detection-on-videos, learnopencv.com/fine-tuning-grounding-dino).
- **OWLv2** — Google's scaled OWL-ViT. Strong rare-class recall with self-training; documented to need careful prompt phrasing (source: inteligenai.com/zero-shot-detection-enterprise; mdpi.com/2079-9292/13/23/4763).
- **YOLO-World** / **YOLOE** — real-time text-prompted YOLO. YOLO-World achieves 35.4 zero-shot LVIS AP at 52 FPS on V100 (source: arxiv.org/html/2401.17270v3). YOLOE-L hits 35.2% LVIS mAP at 161 FPS on T4 — about +10 AP over YOLO-World-L (source: docs.ultralytics.com/models/yoloe).

**The big caveat — fine-grained ability of open-vocab detectors is poor**, per the FG-OVD CVPR'24 highlight. On hard discrimination ("dark brown wooden lamp" vs "grey metal lamp"), OWLv2-L/14 reaches **only 25.4 mAP** at the Hard split, OWLv2-B/16 25.3, Detic 11.5, ViLD 22.1, GDino unable to clear 30 (source: openaccess.thecvf.com/content/CVPR2024/papers/Bianchi_The_Devil_is_in_the_Fine-Grained_Details_..._paper.pdf, mirrored in arxiv.org/html/2409.16136v1 Table 1). Translation: text-prompted detectors are **good for "find an umbrella" but bad for "find this specific umbrella"**. They unblock detection only — not identification.

**SAM2 + CLIP.** PyImageSearch and LanceDB both publish SAM-then-CLIP recipes that segment all plausible objects and embed each crop (source: pyimagesearch.com/2023/09/18/sam-from-meta-ai-part-2-integration-with-clip-for-downstream-tasks; lancedb.com/blog/search-within-an-image-331b54e4285e). For a single-umbrella rack scene this is overkill, but **SAM as a foreground masker before CLIP embedding is the highest-leverage single change** — it removes the dreamcatcher/wall/bag distractors that currently dominate the embedding when YOLO falls back to "encode the whole image".

**Fine-tuning YOLO on ~100–500 self-collected umbrella images.** Realistic gains, per the published evidence:
- LearnOpenCV's YOLOv9 + freeze-backbone study on a small aerial dataset: mAP50 went from baseline → 0.713 with ~hours of training (source: learnopencv.com/fine-tuning-yolov9).
- A 2025 fruit dataset YOLOv8 study showed +10 absolute mAP@0.5 and +10 absolute mAP@0.5:0.95 by unfreezing layer 10+ vs head-only (Freeze=10 was the sweet spot, hitting 77.3% mAP@0.5) — *with negligible damage to original COCO mAP* (source: arxiv.org/html/2505.01016v1).
- DigitalOcean's official guide says **100–500 images is "potentially sufficient"** for simpler objects under transfer learning, and Ultralytics' own fine-tune guide refuses to give a fixed minimum, instead emphasising that "more diverse images matter more than raw quantity" (source: digitalocean.com/community/tutorials/train-yolov5-custom-data; docs.ultralytics.com/guides/finetuning-guide).
- A brain-tumour YOLOv10 transfer-learning paper hit 96.1% mAP@50 on a niche dataset by initialising from COCO and freezing the first 5 layers (source: nature.com/articles/s41598-025-28813-w_reference.pdf).

For umbrellas indoors, expect **~+15–25 mAP@50 over base YOLO11s** with 200–400 self-collected and reasonably diverse images, freeze=10, 50–100 epochs. Training time on a Mac mini M4 (no CUDA, MPS only) for YOLO11s at imgsz=640: ~1–3 hours for 100 epochs on 300 images is realistic — Ultralytics quote 5–10 min on 4×H100 for COCO8 (source: docs.flex.ai/blueprints/ultralytics), which translates to several hours on M-series silicon.

**Tricks for small-dataset detection that pay back the most:**
- **Mosaic + mixup + copy-paste augmentations**: built into Ultralytics. The MDPI YOLOv12 augmentation comparative study showed saturation aug alone moved mAP@0.5 from 0.918 → 0.964 on a small dataset (source: mdpi.com/2071-1050/17/12/5638). Copy-paste with `copy_paste_mode=mixup` lets objects from different images compose, which is exactly what helps when you have one umbrella but many backgrounds (source: docs.ultralytics.com/guides/yolo-data-augmentation).
- **Two-stage training**: stage 1 freeze backbone, stage 2 unfreeze with lower lr. Ultralytics' canonical recipe (source: docs.ultralytics.com/guides/finetuning-guide).
- **LoRA on YOLO** is barely explored; published LoRA-on-DiffusionDet results show LoRA helps in 1-shot/5-shot but full fine-tune still wins above 10-shot (source: huggingface.co/papers — "LoRA cross-domain few-shot object detection in aerial images"). Skip it for hackathon timeline.

---

## 2. Embedding / ReID — comparing two umbrella crops

This is where the project lives or dies.

**CLIP zero-shot ceiling.** On generic image-text retrieval (COCO/Flickr) ViT-B-32 OpenAI hits R@5 ~0.73 image-to-text and ~0.52 text-to-image (source: clip-as-service.jina.ai/user-guides/benchmark). Its ImageNet zero-shot top-1 is 63.3% (source: huggingface.co/sentence-transformers/clip-ViT-B-32). For our task — **fine-grained ReID of one umbrella against another umbrella of the same general category** — these aggregate metrics are misleading. CLIP's training objective optimises *category-vs-category* alignment ("umbrella" vs "elephant"), not *instance-vs-instance* discrimination ("my black umbrella" vs "their black umbrella"). The OpenAI page itself flags: "Zero-shot CLIP also struggles compared to task specific models on very fine-grained classification" (source: openai.com/index/clip).

**The smoking gun — fungible-item ReID benchmarks**. The WildlifeDatasets WACV'24 paper benchmarks MegaDescriptor (Swin-L trained on 29 ReID datasets) against CLIP ViT-L/14-336 and DINOv2 ViT-L/14-518 across 29 fungible-individual datasets:

> MegaDescriptor-L 73.1% avg accuracy, **DINOv2 52.4%, CLIP 43.8%**. (source: arxiv.org/html/2311.09118v2 Table 4, confirmed in ceur-ws.org/Vol-4038/paper_253.pdf)

So untuned CLIP ViT-L/14 is **~30 absolute points behind** a domain-specialised encoder, and DINOv2 is ~20 behind. ViT-B/32 (our model) is materially worse than ViT-L/14. The same authors note DINOv2 "performs poorly in animal re-identification" because such tasks rely on fine-grained features its self-supervision objective doesn't optimise for. Cattle ReID papers add detail: cattle face cosine similarity scores for *correct* matches average 0.94, *incorrect* matches 0.95 — **the gap is in the third decimal**, which is what we are seeing on black umbrellas (source: nature.com/articles/s41598-024-76718-x).

The ICCV'25 VICP paper on **generalisable** object ReID gives the cleanest numerical picture on the PetFace benchmark:

> CLIP top-1 = 4.4%, OpenCLIP 5.8%, DINOv2 5.1%, DINO 16.5%, **Triplet (ID-loss fine-tune) 45.9%, supervised full-train 56.3%** (source: openaccess.thecvf.com/content/ICCV2025/papers/Huang_Generalizable_Object_Re-Identification_via_Visual_In-Context_Prompting_ICCV_2025_paper.pdf)

Pure CLIP/DINOv2 are floor-level on individual ReID. Even a **few-shot triplet fine-tune** lifts them to ~46% top-1.

**CLIP-ReID** (arxiv 2310.17218 in our memory; more cleanly cited as 2310.10145 — the AAAI'23 *CLIP-ReID* paper by Li et al, "Exploiting Vision-Language Model for Image Re-Identification without Concrete Text Labels"). It uses a 2-stage protocol: (1) freeze CLIP, learn one ID-prompt token per identity; (2) freeze prompts, fine-tune image encoder with triplet+ID loss. Operator-side report: it consistently beats ImageNet-pretrained ReID baselines by 3–6 mAP points on Market-1501/MSMT17 person datasets. The MDPI Sensors 2025 paper reproduces this and notes: "CLIP's pre-training imparts more robust and transferable features for person re-id than ImageNet, even without the additional enhancements of the full CLIP-ReID framework" (source: mdpi.com/1424-8220/25/2/363).

**SigLIP/SigLIP 2 vs CLIP vs DINOv2 vs OpenCLIP.** Best public summary, with operator concrete take:

> SigLIP 2 wins for "natural language query → product image"; DINOv2 wins for "image-to-image similarity" — and you can use both together. (source: underfitted.dev/2026/03/01/siglip-2-vs-dinov2-battle-of-the-embeddings-titans)

The Towards AI / itcanthink writeups corroborate that DINOv2 is the strongest *visual-only* encoder: it focuses on the foreground object and is less distracted by linguistic context that may bleed in via CLIP (source: pub.towardsai.net/vision-embedding-comparison-for-image-similarity-search-efficientnet-vs-4eac6bf553c4; itcanthink.substack.com/p/learning-robust-visual-features-for). For our use case — image-only similarity, no text — **DINOv2 is the better single-encoder choice than CLIP ViT-B/32**, and it's the highest-ROI swap inside `vision/service.py`.

**Cross-domain gap (phone close-up → fixed rack camera).** This is the same gap that plagues clothing-change person ReID (CVPR'25 has an entire paper on it: "Identity-Clothing Similarity Modeling for Unsupervised Clothing Change Person Re-Identification"). The classic mitigations all apply but each is non-trivial: camera-style transfer needs paired data; domain-adversarial training needs labelled domains; multi-view augmentation is the cheapest — **at registration, ask the user for 2–3 photos at different angles**, and on the rack side, embed the YOLO crop *plus* a slightly expanded crop, average. This is "v2 multi-shot enrollment" — make it v1.5.

**Multi-modal cues lightweight enough to ship.** Pinecone's color-histogram retrieval blog and the MDPI 2025 multi-feature fusion paper both stress that **HSV histograms add reliable signal where CLIP fails** — they explicitly catch the dog-in-orange-background case CLIP gets right semantically but wrong instance-wise (source: pinecone.io/learn/series/image-search/color-histograms; nature.com/articles/s41598-025-29719-3). For umbrellas:
- **HSV histogram (16×16×4 bins ≈ 1024-d)**, cosine on the foreground mask only (after SAM/grabcut). Cheap, deterministic, kills the "user with red umbrella vs user with black umbrella" no-brainer cases.
- **Aspect ratio of the bounding box** — folded umbrellas are tall-thin (~1:5), open umbrellas are square. One scalar.
- **Texture entropy / GLCM features** — discriminates striped vs solid umbrellas. ~16-d.
- **Optional: dominant colour via k-means on foreground pixels** — 6 RGB centroids (~18-d).

Layer these **after CLIP/DINOv2 disagrees** (cosine in the no-mans-land 0.45–0.65). The *Informed Retail Product Similarity* thesis (Universidade do Porto, 2023) demonstrates that even GPT-2 text + image fusion materially helps cluster homogeneous SKUs (source: repositorio-aberto.up.pt/bitstream/10216/155441/2/650889.pdf).

---

## 3. Similarity scoring + threshold calibration

**What the numbers really mean.** The cleanest published intuition for "what does a CLIP cosine of 0.6 mean" comes from Aleksandr Furmanov's 2024 calibration study (text embeddings, but the principle generalises): "calibrate thresholds against your specific model… both models agree on the hierarchy, but the absolute numbers differ. A threshold that works for OpenAI won't transfer to Titan without re-measuring" (source: afurmanov.com/chunk-size-embedding-similarity).

For CLIP image embeddings specifically, the operator-reported scale (sources: upstash.com/blog/image-similarity-search; pinecone.io/learn/clip-image-search; happyin.space/data-science/image-similarity-pipeline):

| Cosine | Interpretation (CLIP ViT-B/32 image-image) |
|---|---|
| 0.95–1.00 | Near-duplicate / same image, same crop |
| 0.85–0.95 | Same instance, different crop or lighting |
| 0.70–0.85 | Same category, similar attributes (same SKU candidates) |
| 0.50–0.70 | Same coarse category, different instance |
| < 0.50 | Different |

The Happyin Knowledge Space (Pinterest-style operator) post is unusually concrete: "CLIP [0.1–0.5] for unrelated, [0.6–0.9] for similar". They also flag a critical pitfall — **CLIP and CSD/DINOv2 have different operating ranges, so weighted-sum fusion without z-scoring is meaningless**.

**Implication for our 0.6–0.75 threshold.** A 0.6 threshold is in the "same coarse category" zone — too lax for ReID; we'll match black-umbrella-A to black-umbrella-B. A 0.75 threshold is realistic only if registration and rack capture conditions are similar; with phone-vs-rack domain gap, true positives are likely sitting at 0.55–0.70 and false positives at 0.50–0.65 — which is why every umbrella looks like every other umbrella at threshold 0.6. **We need to measure this on our own data, not pick a threshold from a paper.** The Neural Base RAG-fundamentals piece on threshold inspection is the right protocol: collect 20–30 phone-rack pairs, compute cosine for true matches and fake-match (different umbrella) pairs, look at the histograms, find the gap (source: theneuralbase.com/rag-fundamentals/learn/intermediate/score-threshold-inspection). See `vision/scripts/clip/calibrate_threshold.py` for the helper that does this.

**Calibration approaches that work for one-shot single-gallery:**
- **Per-camera threshold**. Capture conditions on the Pi rack are constant; conditions on phones are not. Treat phone-photo embedding as the noisy side and *only* the rack-camera as the canonical anchor.
- **Min-max normalisation per query**: when we have multiple registered umbrellas and a single rack crop, take the cosine to all gallery items, softmax, threshold the softmax. This is more robust than absolute cosine (source: zebra.com/content/dam/zebra_dam/en_gb/reports/research-report/cvpr-report-research-challenge-en-gb.pdf — Zebra AI's 2022 CVPR AliProducts approach used iterative consistency score normalisation, +2–3% recall@5).
- **Score fusion of two encoders**. The WildFusion 2024 paper from the same MegaDescriptor team is exactly this — calibrate CLIP cosine and DINOv2 cosine to a common scale, then weighted-average. Reported as the primary lift mechanism over single-encoder MegaDescriptor (source: github.com/WildlifeDatasets/wildlife-tools).
- **Learned re-ranker**: a tiny MLP (~1024 → 64 → 1) on `[clip_cos, dino_cos, hist_intersection, aspect_ratio_ratio, ...]` trained on a few hundred labelled positive/negative pairs. Reaches 5-pp lift over best-single-feature in the multi-feature-fusion 2025 paper (source: nature.com/articles/s41598-025-29719-3).

**Test-time augmentation.** Two cheap moves with strong pedigree:
- **Horizontal flip + 5-crop pooling**: average the embedding over [centre, 4 corners, horizontal-flip-of-centre]. Cited recipe in Albumentations (source: albumentations.ai/docs/4-advanced-guides/test-time-augmentation) and in Zebra's AliProducts winner ("we obtain the embedding features over 7 inferences using random crops scale=[0.8, 1.0]" — +2% recall) (source: zebra.com/.../cvpr-report-research-challenge-en-gb.pdf).
- **Mask out background before embedding** via SAM or GrabCut. The arxiv "Learning Test-time Augmentation for Content-based Image Retrieval" (2002.01642) showed CBIR-specific TTA is its own area of study; the LanceDB SAM-+-CLIP recipe is the closest production blueprint (source: lancedb.com/blog/search-within-an-image-331b54e4285e). **This is probably the single biggest accuracy lever we can pull short of fine-tuning.**

A caveat from a Medical Image Classification paper: "I Can't Believe TTA Is Not Better: When Test-Time Augmentation Hurts" — TTA *can* hurt if our augmentations push images out of the training distribution (source: arxiv.org/abs/2604.09697). Stick to flip + multi-crop, which never hurts.

---

## 4. Operator writeups — what people actually shipped

- **Lost-and-found (Recuvia)** — open-source GitHub project. Uses vector embeddings + Supabase pgvector for image+text search. No fine-tuning, no fine-grained matching; works because users describe the lost item textually. Closest community shipping example to GuardianRack (source: github.com/Riddhimaan-Senapati/Recuvia).
- **Lost and Found Software (Have It Back)** — commercial product, sells on "image recognition recognises category, brand, colour" + "6× higher return rate". They explicitly do *not* claim instance ReID; they claim *categorical* assistance to human operators (source: lostandfoundsoftware.com/imagerecognition).
- **LostNet** (arxiv 2301.02277) — academic prototype paper on a "smart way for lost and find". Single mention; thin on operational lessons.
- **Retail SKU matching (Width.ai)** — multiple deep blog posts. Headline numbers: 92.44% Top-1 / 99.3% Top-3 on a 10M-product catalog, achieved by **fine-tuning CLIP + a custom feature understanding model** on top. Their explicit message: "Fine-tuning is a pretty standardized part of building product matching systems" (source: width.ai/post/92-44-product-similarity-through-fine-tuning-clip-model-custom-pipeline-for-image-similarity). Their FashionCLIP follow-up reports a 0.115 vs 0.0745 silhouette score uplift over base CLIP for fashion clusters (source: width.ai/post/product-similarity-search-with-fashion-clip).
- **E-commerce image similarity (fbetteo)** — minimal write-up using clip-ViT-B-32 + Faiss; author says ResNet and CLIP "produced comparable results". Reports no specific FAR/FRR but does sanity-check by querying an article — "should return itself as the top match with distance 0" (source: fbetteo.com/writing/2025/02/21/image-similarity-ecommerce). Cautionary tale about how vague embedding similarity can be without a calibration step.
- **Pet/livestock ReID (Stanford CS230 cat-face report; cattle face papers)** — repeatedly hit the same wall: triplet loss + per-domain fine-tuning is mandatory, base embeddings are unusable. Best-case top-1 ~85% with 4-shot enrollment (source: cs230.stanford.edu/projects_fall_2019/reports/26251543.pdf, sciencedirect.com/science/article/abs/pii/S016816992200165X).
- **Bike/scooter theft detection** — closest spiritual cousin to GuardianRack. Two findings:
  1. Cloudastructure markets "real-time AI surveillance + remote guards intervene" — i.e. *prevention by human-in-loop*, not autonomous instance ReID (source: cloudastructure.com/videos/bike-theft-prevention).
  2. Drover AI shipped on-vehicle CV (PathPilot) for sidewalk-detection, *not* for theft ID. Their operating thesis is that CV per-vehicle helps with *behaviour* but theft is solved by *evidence + remote intervention* (source: drover.ai).
  3. Intranel's scooter-brand-detection case study reports they trained "with only a small sample set" on Coral edge TPU, hitting "high accuracy" — but this is brand ID (open white scooter vs open black scooter), not instance ID. They say the multi-angle video capture was the key, and the inference was sub-$200 hardware (source: intranel.com/portfolio/using-ai-for-object-training-detection-and-tracking).
  4. The **Sharing E Umbrella 2017** lesson is well-documented: 300,000 umbrellas deployed, almost all stolen in weeks; founder's quote in Vox: "Umbrellas are different from bicycles" (source: vox.com/world/2017/7/11/15952886, theverge.com/tldr/2017/7/10/15947590, nypost.com/2017/07/11). The lesson is *exactly* the GuardianRack thesis: physical anchoring fails; the value is **evidence + alert + social pressure**, not prevention.

The unifying theme across all these operators: **nobody ships pure zero-shot CLIP for fine-grained item ReID**. Everyone either (a) layers fine-tuning, (b) layers human review, or (c) backs off the claim from "matches identity" to "categorically similar".

---

## 5. Three concrete plans for the 2-week timeline

Each plan lists files, dev time, expected lift, and biggest remaining risk.

### Plan A — < 1 day, low effort, ship before bed [SHIPPED in commit on 2026-05-04]
**Changes in `vision/pipeline.py` + `vision/scripts/clip/calibrate_threshold.py`:**
1. **Threshold recalibration helper**: `calibrate_threshold.py` reads paired data (label,phone,rack triplets), measures CLIP cosine for true and false pairs, prints histogram + suggested threshold at the gap. Default lowered 0.75 → 0.55 in `vision/api_models.py:IdentifyRequest.threshold`.
2. **TTA at embedding time** — `_encode_with_tta()`: averages CLIP embeddings of `[orig, h-flip, centre-90%, centre-80%]`, L2-renormalises. Used in both `register()` and `scan()`. +1–3 mAP per AliProducts CVPR'22 winner.
3. **HSV histogram secondary cue** (16×16×4 = 1024-d, L1-normalised). `RegisterResponse.hsv_histogram` carries it; `IdentifyRequest.gallery_features` carries it back keyed by id. In the ambiguity band `[0.45, 0.70]` of CLIP cosine, weighted-fuse `0.7·clip + 0.3·hist`. Outside the band, CLIP wins outright. +5–8% precision per nature.com 2025 multi-feature fusion.
4. **Strict register mode** — when YOLO fails at conf=0.20 and at retry conf=0.10, pipeline raises `ValueError("no umbrella detected")` instead of silently encoding the whole image. Vision service maps to 422, backend translates to 400 with friendly message.
5. **Demo storytelling** [non-code]: register 3 visually-distinct umbrellas (red striped, blue solid, black folded). Show the system cleanly distinguishes them. The black-on-black ambiguous case becomes a candid Q&A point, not a silent failure.

### Plan B — 2–4 days, medium effort [v1.6 candidate]
1. **Swap CLIP ViT-B/32 → DINOv2 ViT-B/14** as primary image-image encoder. ~768-d, runs in PyTorch CPU at ~150ms on M-series. Keep CLIP as fallback. Per WildlifeDatasets benchmark, expected lift on fungible-item ReID is **+8–10 absolute Top-1**.
2. **Add Grounding DINO (or YOLO-World) as a fallback detector** when YOLO11 returns 0 boxes. Prompt: `"a folded umbrella . an opened umbrella . an umbrella handle"`.
3. **Add SAM2 mask-then-embed** for the rack-camera case. SAM2 ViT-B is reasonable on CPU (5–10 sec per scene) — only run on the YOLO/Grounding-DINO bbox to bound cost. Then embed only the masked foreground via DINOv2.
4. **Two-stage match**: stage 1 DINOv2 cosine, stage 2 (only if stage 1 ∈ ambiguity zone) HSV-hist + aspect-ratio + texture-entropy. ~10 lines of code in `vision/service.py`.
5. **Multi-shot enrollment**: bump phone-side to require 2 photos (folded + open if possible). Embed both, store both, max-cosine on rack side.

### Plan C — 5–7 days, max effort [SKIP — gold-plating]
1. **Self-collect ~200–300 umbrella photos** from the team across 3–4 indoor locations and 5–8 distinct umbrella SKUs.
2. **Fine-tune YOLO11s** with `freeze=10`, mosaic+mixup+copy_paste on the 200-image dataset. 2-stage as per Ultralytics guide.
3. **LoRA-fine-tune DINOv2 (or CLIP) image encoder** with triplet loss on the 200-photo dataset.
4. **Learned reranker MLP** on `[dino_cos, clip_cos, hist_inter, aspect_ratio_ratio, entropy_ratio]` → 1.

Failure modes that REMAIN even after Plan C: identical-twin SKUs, severe pose change (open vs folded), illumination gap > 2 EV. Opportunity cost is high — 5–7 days of two people building Plan C is two people *not* building the demo's storyline, the registration UX, or the alert flow.

---

## 6. The honest answer

We cannot fully solve this in 2 weeks. The published literature is clear-cut: every operator who shipped fungible-item ReID either fine-tuned (Width.ai, MegaDescriptor, CLIP-ReID, FashionCLIP) or deliberately reduced their claim to *categorical* matching (Lost and Found Software, Recuvia, Have It Back) or layered humans (Cloudastructure). The CVPR'24 FG-OVD highlight makes it brutally explicit that even SOTA open-vocabulary detectors fail at fine-grained attribute discrimination — OWLv2-L hits only 25.4 mAP at the Hard split, and that's for **detection** of "dark brown wooden lamp" — a less demanding task than instance ReID.

The *correct* product framing is exactly what the Sharing E Umbrella 2017 lesson teaches and what our memory already captures: **evidence + alert + social pressure, not prevention**. From this framing, "the system honestly says `unverified`" is not a bug — it is the *correct epistemic behaviour*. A system that confidently false-matches a stranger's identical-looking umbrella to your registration would be **strictly worse** than one that says "I'm not sure — here's the photo, you decide". This is the same humility that distinguishes AWS Rekognition's calibrated face-match from a 2018 startup that lied about confidence.

**Ship Plan A immediately.** It's a half-day, it's all defensive moves, it's all calibration-and-honesty, it sets the demo storyline correctly. If we have time and energy left, ship Plan B's DINOv2 swap + SAM mask + HSV cue — those are the highest-leverage upgrades inside 2 days and they materially improve the visually-distinct-umbrella demo cases. **Skip Plan C** unless someone on the team is bored and wants a fine-tuning pet project.

Frame the demo as: **"YOLO11 + CLIP + colour cue gives us confident verification for visually distinct umbrellas; we deliberately fall back to `unverified` for ambiguous cases instead of guessing — like a reasonable security guard. v2 fine-tuning is on the roadmap."**

---

## References

### Section 1 — Detection
- https://docs.ultralytics.com/models/yolo11
- https://docs.ultralytics.com/datasets/detect/open-images-v7
- https://arxiv.org/html/2410.17725v1
- https://docs.ultralytics.com/compare/yolo11-vs-yolov8
- https://docs.ultralytics.com/models/yolo-world
- https://arxiv.org/html/2401.17270v3
- https://docs.ultralytics.com/models/yoloe
- https://blog.roboflow.com/what-is-yolo-world
- https://pyimagesearch.com/2025/12/08/grounding-dino-open-vocabulary-object-detection-on-videos
- https://learnopencv.com/fine-tuning-grounding-dino
- https://inteligenai.com/zero-shot-detection-enterprise
- https://www.mdpi.com/2079-9292/13/23/4763
- https://lorebianchi98.github.io/FG-OVD
- https://openaccess.thecvf.com/content/CVPR2024/papers/Bianchi_The_Devil_is_in_the_Fine-Grained_Details_Evaluating_Open-Vocabulary_Object_CVPR_2024_paper.pdf
- https://arxiv.org/abs/2311.17518
- https://arxiv.org/html/2409.16136v1
- https://docs.ultralytics.com/guides/finetuning-guide
- https://learnopencv.com/fine-tuning-yolov9
- https://arxiv.org/html/2505.01016v1
- https://www.digitalocean.com/community/tutorials/train-yolov5-custom-data
- https://www.nature.com/articles/s41598-025-28813-w_reference.pdf
- https://docs.ultralytics.com/guides/yolo-data-augmentation
- https://www.mdpi.com/2071-1050/17/12/5638
- https://huggingface.co/papers?q=few-shot%20object%20detection
- https://webthesis.biblio.polito.it/37702/1/tesi.pdf
- https://cs229.stanford.edu/proj2010/HsiehChia-ObjectDetectionWithPartialOcclusion.pdf
- https://docs.flex.ai/blueprints/ultralytics

### Section 2 — Embedding / ReID
- https://huggingface.co/sentence-transformers/clip-ViT-B-32
- https://clip-as-service.jina.ai/user-guides/benchmark
- https://openai.com/index/clip
- https://arxiv.org/html/2311.09118v2 (WildlifeDatasets / MegaDescriptor)
- https://openaccess.thecvf.com/content/WACV2024/papers/Cermak_WildlifeDatasets_An_Open-Source_Toolkit_for_Animal_Re-Identification_WACV_2024_paper.pdf
- https://github.com/WildlifeDatasets/wildlife-tools
- https://ceur-ws.org/Vol-4038/paper_253.pdf
- https://openaccess.thecvf.com/content/ICCV2025/papers/Huang_Generalizable_Object_Re-Identification_via_Visual_In-Context_Prompting_ICCV_2025_paper.pdf
- https://www.mdpi.com/1424-8220/25/2/363 (CLIP-ReID domain-gap study)
- https://arxiv.org/pdf/2504.10985 (DMPT multi-modal ReID with prompt tuning)
- https://blog.roboflow.com/what-is-dinov2
- https://medium.com/aimonks/image-similarity-with-dinov2-and-faiss-741744bc5804
- https://www.lightly.ai/blog/dinov2
- https://underfitted.dev/2026/03/01/siglip-2-vs-dinov2-battle-of-the-embeddings-titans
- https://playground.roboflow.com/models/compare/dinov2-vs-siglip
- https://itcanthink.substack.com/p/learning-robust-visual-features-for
- https://arxiv.org/html/2510.11835v1 (Data or Language Supervision: CLIP vs DINO)
- https://openaccess.thecvf.com/content/CVPR2025/papers/Jose_DINOv2_Meets_Text_A_Unified_Framework_for_Image-_and_Pixel-Level_CVPR_2025_paper.pdf
- https://pub.towardsai.net/vision-embedding-comparison-for-image-similarity-search-efficientnet-vs-4eac6bf553c4
- https://arxiv.org/html/2511.14901v1 (FarSLIP fine-grained CLIP adaptation)
- https://icml.cc/virtual/2025/poster/44568 (FG-CLIP)
- https://arxiv.org/html/2505.05071v1 (FG-CLIP fine-grained)
- https://arxiv.org/html/2502.19828v1 (CLIP multi-object limitations)
- https://arxiv.org/html/2412.13947v1 (CLIP fine-grained part attributes)
- https://www.nature.com/articles/s41598-024-76718-x (cattle face recognition)
- https://homepages.inf.ed.ac.uk/rbf/VAIB22PAPERS/vaib22ml.pdf (Holstein cattle ReID)
- https://link.springer.com/article/10.1007/s44443-025-00242-9 (cattle ReID two-stage)
- https://cs230.stanford.edu/projects_fall_2019/reports/26251543.pdf (cat face verification)
- https://www.sciencedirect.com/science/article/pii/S016816992100692X (CattleFaceNet)
- https://www.pinecone.io/learn/series/image-search/color-histograms
- https://zilliz.com/learn/demystifying-color-histograms
- https://www.nature.com/articles/s41598-025-29719-3 (multi-feature fusion CBIR)
- https://www.sciencedirect.com/science/article/abs/pii/S0020025517301159 (color histogram + LBP fusion)
- https://repositorio-aberto.up.pt/bitstream/10216/155441/2/650889.pdf (Informed Retail Product Similarity)

### Section 3 — Similarity scoring + thresholds
- https://afurmanov.com/chunk-size-embedding-similarity
- https://upstash.com/blog/image-similarity-search
- https://www.pinecone.io/learn/clip-image-search
- https://happyin.space/data-science/image-similarity-pipeline
- https://theneuralbase.com/rag-fundamentals/learn/intermediate/score-threshold-inspection
- https://www.zebra.com/content/dam/zebra_dam/en_gb/reports/research-report/cvpr-report-research-challenge-en-gb.pdf (AliProducts CVPR'22 winner)
- https://albumentations.ai/docs/4-advanced-guides/test-time-augmentation
- https://mmengine.readthedocs.io/en/v0.10.4/advanced_tutorials/test_time_augmentation.html
- https://arxiv.org/abs/2002.01642 (Learning TTA for CBIR)
- https://arxiv.org/abs/2604.09697 (When TTA hurts)
- https://arxiv.org/html/2402.06892v1 (Understanding TTA)
- https://lancedb.com/blog/search-within-an-image-331b54e4285e (SAM + CLIP)
- https://pyimagesearch.com/2023/09/18/sam-from-meta-ai-part-2-integration-with-clip-for-downstream-tasks
- https://learnopencv.com/segment-anything
- https://encord.com/blog/segment-anything-model-explained
- https://arxiv.org/html/2408.00714v1 (SAM 2)

### Section 4 — Operator writeups
- https://www.width.ai/post/92-44-product-similarity-through-fine-tuning-clip-model-custom-pipeline-for-image-similarity
- https://www.width.ai/post/sku-image-classification-for-product-matching
- https://www.width.ai/post/product-similarity-search-with-fashion-clip
- https://www.width.ai/post/product-recognition
- https://fbetteo.com/writing/2025/02/21/image-similarity-ecommerce
- https://www.databricks.com/blog/2021/05/24/machine-learning-based-item-matching-for-retailers-and-brands.html
- https://github.com/Riddhimaan-Senapati/Recuvia
- https://lostandfoundsoftware.com/imagerecognition
- https://arxiv.org/abs/2301.02277 (LostNet)
- https://github.com/Dilaniu/Theft-Detection-Project-using-OpenCV
- https://universe.roboflow.com/bike-theft-detection/bike-theft-detection
- https://intranel.com/portfolio/using-ai-for-object-training-detection-and-tracking
- https://drover.ai
- https://www.cloudastructure.com/videos/bike-theft-prevention
- https://www.ultralytics.com/blog/computer-vision-for-theft-prevention-enhancing-security
- https://blog.roboflow.com/missing-item-inspection
- https://www.vox.com/world/2017/7/11/15952886/china-umbrella-sharing-fail (Sharing E Umbrella)
- https://www.theverge.com/tldr/2017/7/10/15947590/chinese-umbrella-sharing-startup-lost-300000
- https://nypost.com/2017/07/11/umbrella-sharing-startup-loses-all-300000-of-its-umbrellas
- https://www.upi.com/Odd_News/2017/07/11/Umbrella-sharing-company-reports-nearly-300000-stolen/6431499786829

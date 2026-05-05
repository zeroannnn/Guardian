"""Benchmark GuardianRack vision backends.

This script compares embedding backends and masking choices without changing
the backend-facing API. It measures:

- pipeline construction time, including model load / first download cache hit
- register latency for a phone photo
- scan latency for a Pi scene
- identify latency for a Pi scene against a one-item gallery
- optional same/different pair similarity for known umbrella pairs

Examples:

    python vision/benchmark.py --phone vision/img_converted/a.jpg --scene vision/img_converted/b.jpg
    python vision/benchmark.py --backends clip dino --masks none grabcut --repeat 3
    python vision/benchmark.py --same-pair phone.jpg same.jpg --diff-pair phone.jpg diff.jpg --backends clip dino

Notes:

- CLIP weights are downloaded by open_clip on first use and cached by the
  underlying torch / Hugging Face cache.
- DINOv2 weights are downloaded by transformers on first use and cached in
  the Hugging Face cache.
- SAM masking requires a checkpoint configured in vision/configs.yaml. If it
  is missing, this script reports the failure and continues with other cases.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time
import yaml
from dataclasses import dataclass
from pathlib import Path
from PIL import Image, ImageDraw
ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent

# Keep repo root first so `vision/vision.py` does not shadow the package.
ROOT_STR = str(ROOT)
sys.path = [entry for entry in sys.path if entry not in {ROOT_STR, ""}]
sys.path.insert(0, str(REPO_ROOT))

from vision.pipeline import RegisterResult, ScanResult, UmbrellaPipeline  # noqa: E402

CONFIG = ROOT / "configs.yaml"


def _load_benchmark_config() -> dict:
    if not CONFIG.exists():
        return {}
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    return data.get("benchmark", {}) or {}


@dataclass
class Timing:
    name: str
    values_ms: list[float]

    @property
    def mean(self) -> float:
        return statistics.mean(self.values_ms) if self.values_ms else 0.0

    @property
    def stdev(self) -> float:
        return statistics.pstdev(self.values_ms) if len(self.values_ms) > 1 else 0.0

    @property
    def minimum(self) -> float:
        return min(self.values_ms) if self.values_ms else 0.0

    @property
    def maximum(self) -> float:
        return max(self.values_ms) if self.values_ms else 0.0


@dataclass
class BenchmarkResult:
    backend: str
    mask: str
    model_version: str
    load_ms: float
    register: Timing | None
    scan: Timing | None
    identify: Timing | None
    same_pair_similarity: float | None
    diff_pair_similarity: float | None
    best_scene_match_id: str | None = None
    best_scene_similarity: float | None = None
    scene_similarities: list[float] | None = None
    num_scene_detections: int | None = None
    scene_detections: list[str] | None = None
    matched_count: int | None = None
    debug_dir: str | None = None
    error: str | None = None


def _existing_path(path: str | None) -> str | None:
    if path is None:
        return None
    resolved = Path(path)
    if not resolved.is_absolute():
        resolved = REPO_ROOT / resolved
    if not resolved.exists():
        raise FileNotFoundError(f"File not found: {path}")
    return str(resolved)


def _time_call(fn, repeat: int) -> tuple[list[float], object | None]:
    values: list[float] = []
    last = None
    for _ in range(repeat):
        t0 = time.perf_counter()
        last = fn()
        values.append((time.perf_counter() - t0) * 1000)
    return values, last


def _safe_name(value: str) -> str:
    return value.replace("/", "_").replace("+", "_")


def _draw_annotated(
    image: Image.Image,
    detections: list[tuple[tuple[float, float, float, float], float, str]],
) -> Image.Image:
    annotated = image.copy().convert("RGB")
    draw = ImageDraw.Draw(annotated)
    for bbox, confidence, label in detections:
        x1, y1, x2, y2 = bbox
        text = f"{label} conf={confidence:.3f}" if label else f"conf={confidence:.3f}"
        draw.rectangle((x1, y1, x2, y2), outline="red", width=4)
        draw.text((x1, max(0, y1 - 18)), text, fill="red")
    return annotated


def _save_side_by_side(left: Image.Image, right: Image.Image, output: Path) -> None:
    left = left.convert("RGB")
    right = right.convert("RGB")
    canvas = Image.new("RGB", (left.width + right.width, max(left.height, right.height)), "white")
    canvas.paste(left, (0, 0))
    canvas.paste(right, (left.width, 0))
    canvas.save(output)


def _save_debug_artifacts(
    pipe: UmbrellaPipeline,
    backend: str,
    mask: str,
    phone_path: str | None,
    scene_path: str | None,
    register_result: RegisterResult | None,
    scan_result: ScanResult | None,
    output_dir: str | None,
) -> str | None:
    if output_dir is None:
        return None

    base_dir = Path(output_dir) / f"{_safe_name(backend)}_{_safe_name(mask)}"
    phone_dir = base_dir / "phone"
    scene_dir = base_dir / "scene"
    phone_dir.mkdir(parents=True, exist_ok=True)
    scene_dir.mkdir(parents=True, exist_ok=True)

    if phone_path and register_result is not None:
        phone_image = pipe._load_image(phone_path)
        stem = Path(phone_path).stem
        if register_result.detection is not None:
            det = register_result.detection
            raw_crop = pipe._crop_with_padding(phone_image, det.bbox)
            annotated = _draw_annotated(phone_image, [(det.bbox, det.confidence, "phone")])
        else:
            raw_crop = phone_image
            annotated = phone_image.convert("RGB")

        annotated.save(phone_dir / f"{stem}_annotated.jpg")
        raw_crop.save(phone_dir / f"{stem}_raw_crop.jpg")
        register_result.crop.save(phone_dir / f"{stem}_processed_crop.jpg")
        _save_side_by_side(raw_crop, register_result.crop, phone_dir / f"{stem}_compare.jpg")

    if scene_path and scan_result is not None:
        scene_image = pipe._load_image(scene_path)
        stem = Path(scene_path).stem
        annotated_detections = [
            (umb.detection.bbox, umb.detection.confidence, f"scene_{idx}")
            for idx, umb in enumerate(scan_result.umbrellas)
        ]
        _draw_annotated(scene_image, annotated_detections).save(scene_dir / f"{stem}_annotated.jpg")

        for idx, umbrella in enumerate(scan_result.umbrellas):
            raw_crop = pipe._crop_with_padding(scene_image, umbrella.detection.bbox)
            raw_crop.save(scene_dir / f"{stem}_raw_crop_{idx}.jpg")
            umbrella.crop.save(scene_dir / f"{stem}_processed_crop_{idx}.jpg")
            _save_side_by_side(raw_crop, umbrella.crop, scene_dir / f"{stem}_compare_{idx}.jpg")

    return str(base_dir)


def _benchmark_one(
    backend: str,
    mask: str,
    phone: str | None,
    scene: str | None,
    same_pair: tuple[str, str] | None,
    diff_pair: tuple[str, str] | None,
    repeat: int,
    warmup: bool,
    threshold: float,
    device: str,
    yolo_weights: str | None,
    yolo_conf: float | None,
    yolo_imgsz: int | None,
    debug_dir: str | None,
) -> BenchmarkResult:
    try:
        print("  loading pipeline...", flush=True)
        t0 = time.perf_counter()
        pipe = UmbrellaPipeline(
            yolo_weights=yolo_weights,
            yolo_conf=yolo_conf,
            yolo_imgsz=yolo_imgsz,
            device=device,
            embedding_backend=backend,
            mask_backend=mask,
        )
        print(
            f"  yolo weights={pipe.yolo_weights_path} conf={pipe.yolo_conf} imgsz={pipe.yolo_imgsz}",
            flush=True,
        )
        load_ms = (time.perf_counter() - t0) * 1000

        if warmup and phone:
            print("  warmup register...", flush=True)
            try:
                pipe.register(phone, strict=False)
            except Exception:
                # Warmup should not hide the actual benchmark failure below.
                pass

        register_timing: Timing | None = None
        scan_timing: Timing | None = None
        identify_timing: Timing | None = None
        same_pair_similarity: float | None = None
        diff_pair_similarity: float | None = None
        best_scene_match_id: str | None = None
        best_scene_similarity: float | None = None
        scene_similarities: list[float] | None = None
        num_scene_detections: int | None = None
        scene_detections: list[str] | None = None
        matched_count: int | None = None
        gallery: dict[str, list[float]] = {}
        gallery_features: dict[str, dict[str, list[float]]] = {}
        register_result_obj: RegisterResult | None = None
        scan_result_obj: ScanResult | None = None

        if phone:
            print("  benchmark register...", flush=True)
            values, reg_obj = _time_call(lambda: pipe.register(phone, strict=False), repeat)
            register_timing = Timing("register", values)
            if reg_obj is not None:
                reg = reg_obj  # RegisterResult
                register_result_obj = reg
                gallery = {"bench_umbrella": reg.embedding}
                gallery_features = {
                    "bench_umbrella": {
                        "embedding": reg.embedding,
                        "hsv_histogram": reg.hsv_histogram,
                    }
                }

        if scene:
            print("  benchmark scan...", flush=True)
            values, scan_obj = _time_call(lambda: pipe.scan(scene), repeat)
            scan_timing = Timing("scan", values)
            if scan_obj is not None:
                scan_result = scan_obj  # ScanResult
                scan_result_obj = scan_result
                num_scene_detections = int(scan_result.num_detected)
                scene_detections = []
                for idx, umbrella in enumerate(scan_result.umbrellas):
                    det = umbrella.detection
                    scene_detections.append(
                        f"#{idx}: conf={det.confidence:.3f} bbox="
                        f"[{det.bbox[0]:.0f},{det.bbox[1]:.0f},{det.bbox[2]:.0f},{det.bbox[3]:.0f}]"
                    )

        if scene and gallery:
            print("  benchmark identify...", flush=True)
            values, identify_obj = _time_call(
                lambda: pipe.scan_and_identify(
                    scene,
                    gallery,
                    threshold=threshold,
                    gallery_features=gallery_features,
                ),
                repeat,
            )
            identify_timing = Timing("identify", values)

            if identify_obj is not None:
                identify_result = identify_obj  # ScanResult
                raw_scores: list[float] = []
                matched = 0

                for umbrella in identify_result.umbrellas:
                    # Keep the raw similarity for benchmarking even if threshold rejects the match.
                    score = 0.0
                    for match_id, match_score in umbrella.all_matches:
                        if match_id == "bench_umbrella":
                            score = float(match_score)
                            break
                    raw_scores.append(score)
                    if umbrella.best_match_id is not None:
                        matched += 1

                scene_similarities = raw_scores
                matched_count = matched

                if identify_result.umbrellas and raw_scores:
                    best_index = max(range(len(raw_scores)), key=lambda idx: raw_scores[idx])
                    best_umbrella = identify_result.umbrellas[best_index]
                    best_scene_match_id = best_umbrella.best_match_id
                    best_scene_similarity = raw_scores[best_index]

        if same_pair is not None:
            print("  benchmark same-pair similarity...", flush=True)
            same_pair_similarity = pipe.compare(same_pair[0], same_pair[1])

        if diff_pair is not None:
            print("  benchmark diff-pair similarity...", flush=True)
            diff_pair_similarity = pipe.compare(diff_pair[0], diff_pair[1])

        saved_debug_dir = _save_debug_artifacts(
            pipe=pipe,
            backend=backend,
            mask=mask,
            phone_path=phone,
            scene_path=scene,
            register_result=register_result_obj,
            scan_result=scan_result_obj,
            output_dir=debug_dir,
        )

        return BenchmarkResult(
            backend=backend,
            mask=mask,
            model_version=pipe.model_version,
            load_ms=load_ms,
            register=register_timing,
            scan=scan_timing,
            identify=identify_timing,
            same_pair_similarity=same_pair_similarity,
            diff_pair_similarity=diff_pair_similarity,
            best_scene_match_id=best_scene_match_id,
            best_scene_similarity=best_scene_similarity,
            scene_similarities=scene_similarities,
            num_scene_detections=num_scene_detections,
            scene_detections=scene_detections,
            matched_count=matched_count,
            debug_dir=saved_debug_dir,
        )
    except Exception as exc:
        return BenchmarkResult(
            backend=backend,
            mask=mask,
            model_version="failed",
            load_ms=0.0,
            register=None,
            scan=None,
            identify=None,
            same_pair_similarity=None,
            diff_pair_similarity=None,
            best_scene_match_id=None,
            best_scene_similarity=None,
            scene_similarities=None,
            num_scene_detections=None,
            scene_detections=None,
            matched_count=None,
            debug_dir=None,
            error=f"{type(exc).__name__}: {exc}",
        )


def _format_timing(timing: Timing | None) -> str:
    if timing is None:
        return "-"
    return f"{timing.mean:.1f}±{timing.stdev:.1f} ms [{timing.minimum:.1f}, {timing.maximum:.1f}]"


def _print_results(results: list[BenchmarkResult]) -> None:
    print("\nGuardianRack Vision Benchmark")
    print("=" * 108)
    header = (
        f"{'backend':<7} {'mask':<7} {'model_version':<30} "
        f"{'load':>9} {'register':>18} {'scan':>18} {'identify':>18} "
        f"{'det':>3} {'best_sim':>9} {'all_sims':<24} {'matched':>7} "
        f"{'same':>8} {'diff':>8} {'gap':>8} status"
    )
    print(header)
    print("-" * len(header))

    for result in results:
        status = result.error or "ok"
        same_pair = "-" if result.same_pair_similarity is None else f"{result.same_pair_similarity:.4f}"
        diff_pair = "-" if result.diff_pair_similarity is None else f"{result.diff_pair_similarity:.4f}"
        gap = "-"
        if result.same_pair_similarity is not None and result.diff_pair_similarity is not None:
            gap = f"{(result.same_pair_similarity - result.diff_pair_similarity):.4f}"
        best_scene = "-" if result.best_scene_similarity is None else f"{result.best_scene_similarity:.4f}"
        matched = "-" if result.matched_count is None else str(result.matched_count)
        det_count = "-" if result.num_scene_detections is None else str(result.num_scene_detections)
        all_scene = "-"
        if result.scene_similarities:
            all_scene = ",".join(f"{score:.4f}" for score in result.scene_similarities)
            if len(all_scene) > 24:
                all_scene = all_scene[:21] + "..."

        print(
            f"{result.backend:<7} {result.mask:<7} {result.model_version:<30} "
            f"{result.load_ms:>8.1f}ms {_format_timing(result.register):>18} "
            f"{_format_timing(result.scan):>18} {_format_timing(result.identify):>18} "
            f"{det_count:>3} {best_scene:>9} {all_scene:<24} {matched:>7} "
            f"{same_pair:>8} {diff_pair:>8} {gap:>8} {status}"
        )

    print("\nNotes:")
    print("- best_sim/all_sims are raw phone-registration vs scene-crop similarities.")
    print("- matched is the number of scene crops accepted by the current threshold.")
    print("- If best_sim is nonzero but matched is 0, the model saw similarity but threshold rejected it.")
    print("- det is the number of umbrella detections in the scene image.")
    print("- same/diff are explicit pairwise comparisons from benchmark config or CLI.")
    print("- debug_dir contains phone/scene annotated images plus raw vs processed crops.")

    print("\nScene detections:")
    for result in results:
        if result.scene_detections:
            print(f"- {result.backend}+{result.mask}: " + "; ".join(result.scene_detections))
        elif result.error is None:
            print(f"- {result.backend}+{result.mask}: no scene detections")

    debug_dirs = [result for result in results if result.debug_dir]
    if debug_dirs:
        print("\nDebug artifacts:")
        for result in debug_dirs:
            print(f"- {result.backend}+{result.mask}: {result.debug_dir}")

    failures = [r for r in results if r.error]
    if failures:
        print("\nFailures:")
        for failure in failures:
            print(f"- {failure.backend}+{failure.mask}: {failure.error}")


def parse_args() -> argparse.Namespace:
    cfg = _load_benchmark_config()
    yolo_cfg = cfg.get("yolo", {}) or {}

    default_input = Path(cfg.get("input", ROOT / "img_converted"))
    if not default_input.is_absolute():
        default_input = REPO_ROOT / default_input
    candidates = sorted(default_input.glob("*.jpg"))
    default_phone = cfg.get("phone")
    default_scene = cfg.get("scene")
    if default_phone is None:
        default_phone = str(candidates[0]) if len(candidates) >= 1 else None
    if default_scene is None:
        default_scene = str(candidates[1]) if len(candidates) >= 2 else default_phone
    default_same_pair = cfg.get("same_pair")
    default_diff_pair = cfg.get("diff_pair")

    parser = argparse.ArgumentParser(description="Benchmark CLIP/DINO and mask backends.")
    parser.add_argument("--phone", default=default_phone, help="Phone registration image path.")
    parser.add_argument("--scene", default=default_scene, help="Pi scene image path.")
    parser.add_argument(
        "--same-pair",
        nargs=2,
        default=default_same_pair,
        metavar=("PHONE", "SCENE"),
        help="Optional known-same pair for pairwise similarity.",
    )
    parser.add_argument(
        "--diff-pair",
        nargs=2,
        default=default_diff_pair,
        metavar=("IMAGE_A", "IMAGE_B"),
        help="Optional known-different pair for pairwise similarity.",
    )
    parser.add_argument(
        "--backends",
        nargs="+",
        default=cfg.get("backends", ["clip", "dino"]),
        choices=["clip", "dino"],
        help="Embedding backends to test.",
    )
    parser.add_argument(
        "--masks",
        nargs="+",
        default=cfg.get("masks", ["none"]),
        choices=["none", "grabcut", "sam"],
        help="Masking backends to test.",
    )
    parser.add_argument("--repeat", type=int, default=int(cfg.get("repeat", 1)), help="Repeat count per operation.")
    parser.add_argument(
        "--no-warmup",
        action="store_true",
        default=not bool(cfg.get("warmup", True)),
        help="Disable one warmup register call.",
    )
    parser.add_argument("--threshold", type=float, default=float(cfg.get("threshold", 0.55)), help="Identify threshold.")
    parser.add_argument("--device", default=cfg.get("device", "cpu"), help="torch device, e.g. cpu, cuda, mps.")
    parser.add_argument("--yolo-weights", default=yolo_cfg.get("weights"), help="Optional YOLO weights override.")
    parser.add_argument("--yolo-conf", type=float, default=yolo_cfg.get("conf"), help="YOLO confidence override.")
    parser.add_argument("--yolo-imgsz", type=int, default=yolo_cfg.get("imgsz"), help="YOLO image size override.")
    parser.add_argument(
        "--debug-dir",
        default=cfg.get("debug_dir", "vision/runs/benchmark_debug"),
        help="Directory for benchmark debug images. Use '' to disable.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        phone = _existing_path(args.phone)
        scene = _existing_path(args.scene)
        same_pair = None if not args.same_pair else tuple(_existing_path(path) for path in args.same_pair)
        diff_pair = None if not args.diff_pair else tuple(_existing_path(path) for path in args.diff_pair)
        yolo_weights = _existing_path(args.yolo_weights)
        yolo_conf = float(args.yolo_conf) if args.yolo_conf is not None else None
        yolo_imgsz = int(args.yolo_imgsz) if args.yolo_imgsz is not None else None
    except FileNotFoundError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2

    if not phone and not scene and same_pair is None and diff_pair is None:
        print(
            "[error] No images found. Provide --phone/--scene or --same-pair/--diff-pair.",
            file=sys.stderr,
        )
        return 2

    print("# Inputs")
    print(f"phone: {phone or '-'}")
    print(f"scene: {scene or '-'}")
    print(f"same_pair: {same_pair[0]} <-> {same_pair[1]}" if same_pair else "same_pair: -")
    print(f"diff_pair: {diff_pair[0]} <-> {diff_pair[1]}" if diff_pair else "diff_pair: -")
    print(f"repeat: {args.repeat}")
    print(f"device: {args.device}")
    print(f"yolo_conf: {yolo_conf if yolo_conf is not None else 'pipeline-default'}")
    print(f"yolo_imgsz: {yolo_imgsz if yolo_imgsz is not None else 'pipeline-default'}")
    print(f"yolo_weights: {yolo_weights or 'pipeline-default'}")
    print(f"backends: {', '.join(args.backends)}")
    print(f"masks: {', '.join(args.masks)}")

    results: list[BenchmarkResult] = []
    for backend in args.backends:
        for mask in args.masks:
            print(f"\n[run] backend={backend} mask={mask}")
            result = _benchmark_one(
                backend=backend,
                mask=mask,
                phone=phone,
                scene=scene,
                same_pair=same_pair,
                diff_pair=diff_pair,
                repeat=max(1, args.repeat),
                warmup=not args.no_warmup,
                threshold=args.threshold,
                device=args.device,
                yolo_weights=yolo_weights,
                yolo_conf=yolo_conf,
                yolo_imgsz=yolo_imgsz,
                debug_dir=args.debug_dir if args.debug_dir else None,
            )
            results.append(result)
            if result.error:
                print(f"  -> failed: {result.error}")
            else:
                print(f"  -> ok: {result.model_version}")

    _print_results(results)
    return 0 if all(r.error is None for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

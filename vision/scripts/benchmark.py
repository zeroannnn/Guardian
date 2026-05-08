from __future__ import annotations

import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path = [entry for entry in sys.path if entry not in {str(Path(__file__).resolve().parent), ""}]
sys.path.insert(0, str(ROOT))

from vision.config import get_config, require_path, resolve_path  # noqa: E402
from vision.pipeline import RegisterResult, ScanResult, UmbrellaPipeline  # noqa: E402


@dataclass
class Timing:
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
    same_pair: float | None
    diff_pair: float | None
    best_scene_similarity: float | None = None
    scene_similarities: list[float] | None = None
    num_scene_detections: int | None = None
    matched_count: int | None = None
    debug_dir: str | None = None
    error: str | None = None


def _existing_path(value: str | None) -> str | None:
    path = resolve_path(value)
    if path is None:
        return None
    if not path.exists():
        raise FileNotFoundError(f"File not found: {value}")
    return str(path)


def _time_call(fn, repeat: int) -> tuple[Timing, object | None]:
    values: list[float] = []
    last = None
    for _ in range(repeat):
        t0 = time.perf_counter()
        last = fn()
        values.append((time.perf_counter() - t0) * 1000)
    return Timing(values), last


def _safe_name(value: str) -> str:
    return value.replace("/", "_").replace("+", "_")


def _annotate(image: Image.Image, detections: list[tuple[tuple[float, float, float, float], float, str]]) -> Image.Image:
    annotated = image.copy().convert("RGB")
    draw = ImageDraw.Draw(annotated)
    for bbox, confidence, label in detections:
        x1, y1, x2, y2 = bbox
        draw.rectangle((x1, y1, x2, y2), outline="red", width=4)
        draw.text((x1, max(0, y1 - 18)), f"{label} conf={confidence:.3f}", fill="red")
    return annotated


def _compare_image(left: Image.Image, right: Image.Image) -> Image.Image:
    left = left.convert("RGB")
    right = right.convert("RGB")
    canvas = Image.new("RGB", (left.width + right.width, max(left.height, right.height)), "white")
    canvas.paste(left, (0, 0))
    canvas.paste(right, (left.width, 0))
    return canvas


def _save_debug_artifacts(
    pipe: UmbrellaPipeline,
    backend: str,
    mask: str,
    register_image: str | None,
    scene_image: str | None,
    register_result: RegisterResult | None,
    scan_result: ScanResult | None,
    output_dir: str | None,
) -> str | None:
    if output_dir is None:
        return None
    base_dir = Path(output_dir) / f"{_safe_name(backend)}_{_safe_name(mask)}"
    phone_dir = base_dir / "register"
    scene_dir = base_dir / "scene"
    phone_dir.mkdir(parents=True, exist_ok=True)
    scene_dir.mkdir(parents=True, exist_ok=True)

    if register_image and register_result is not None:
        image = pipe._load_image(register_image)
        stem = Path(register_image).stem
        raw_crop = image if register_result.detection is None else pipe._crop_with_padding(image, register_result.detection.bbox)
        annotated = image.convert("RGB") if register_result.detection is None else _annotate(
            image, [(register_result.detection.bbox, register_result.detection.confidence, "register")]
        )
        annotated.save(phone_dir / f"{stem}_annotated.jpg")
        raw_crop.save(phone_dir / f"{stem}_raw_crop.jpg")
        register_result.crop.save(phone_dir / f"{stem}_processed_crop.jpg")
        _compare_image(raw_crop, register_result.crop).save(phone_dir / f"{stem}_compare.jpg")

    if scene_image and scan_result is not None:
        image = pipe._load_image(scene_image)
        stem = Path(scene_image).stem
        annotated = _annotate(
            image,
            [(umbrella.detection.bbox, umbrella.detection.confidence, f"scene_{index}") for index, umbrella in enumerate(scan_result.umbrellas)],
        )
        annotated.save(scene_dir / f"{stem}_annotated.jpg")
        for index, umbrella in enumerate(scan_result.umbrellas):
            raw_crop = pipe._crop_with_padding(image, umbrella.detection.bbox)
            raw_crop.save(scene_dir / f"{stem}_raw_crop_{index}.jpg")
            umbrella.crop.save(scene_dir / f"{stem}_processed_crop_{index}.jpg")
            _compare_image(raw_crop, umbrella.crop).save(scene_dir / f"{stem}_compare_{index}.jpg")
    return str(base_dir)


def _benchmark_one(
    backend: str,
    mask: str,
    register_image: str | None,
    scene_image: str | None,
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
        t0 = time.perf_counter()
        pipe = UmbrellaPipeline(
            yolo_weights=yolo_weights,
            yolo_conf=yolo_conf,
            yolo_imgsz=yolo_imgsz,
            device=device,
            embedding_backend=backend,
            mask_backend=mask,
        )
        load_ms = (time.perf_counter() - t0) * 1000

        if warmup and register_image:
            try:
                pipe.register(register_image, strict=False)
            except Exception:
                pass

        register_timing = None
        scan_timing = None
        identify_timing = None
        register_result = None
        scan_result = None
        gallery: dict[str, list[float]] = {}
        gallery_features: dict[str, dict[str, list[float]]] = {}

        if register_image:
            register_timing, register_result = _time_call(lambda: pipe.register(register_image, strict=False), repeat)
            if register_result is not None:
                gallery = {"bench_umbrella": register_result.embedding}
                gallery_features = {"bench_umbrella": {
                    "embedding": register_result.embedding,
                    "hsv_histogram": register_result.hsv_histogram,
                }}

        num_scene_detections = None
        if scene_image:
            scan_timing, scan_result = _time_call(lambda: pipe.scan(scene_image), repeat)
            if scan_result is not None:
                num_scene_detections = scan_result.num_detected

        best_scene_similarity = None
        scene_similarities = None
        matched_count = None
        if scene_image and gallery:
            identify_timing, identify_result = _time_call(
                lambda: pipe.scan_and_identify(scene_image, gallery, threshold=threshold, gallery_features=gallery_features),
                repeat,
            )
            if identify_result is not None:
                scene_similarities = []
                matched_count = 0
                for umbrella in identify_result.umbrellas:
                    score = 0.0
                    for match_id, match_score in umbrella.all_matches:
                        if match_id == "bench_umbrella":
                            score = float(match_score)
                            break
                    scene_similarities.append(score)
                    if umbrella.best_match_id is not None:
                        matched_count += 1
                if scene_similarities:
                    best_scene_similarity = max(scene_similarities)

        same_pair_score = pipe.compare(*same_pair) if same_pair else None
        diff_pair_score = pipe.compare(*diff_pair) if diff_pair else None
        saved_debug_dir = _save_debug_artifacts(
            pipe,
            backend,
            mask,
            register_image,
            scene_image,
            register_result,
            scan_result,
            debug_dir,
        )
        return BenchmarkResult(
            backend=backend,
            mask=mask,
            model_version=pipe.model_version,
            load_ms=load_ms,
            register=register_timing,
            scan=scan_timing,
            identify=identify_timing,
            same_pair=same_pair_score,
            diff_pair=diff_pair_score,
            best_scene_similarity=best_scene_similarity,
            scene_similarities=scene_similarities,
            num_scene_detections=num_scene_detections,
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
            same_pair=None,
            diff_pair=None,
            error=f"{type(exc).__name__}: {exc}",
        )


def _format_timing(timing: Timing | None) -> str:
    if timing is None:
        return "-"
    return f"{timing.mean:.1f}±{timing.stdev:.1f} ms [{timing.minimum:.1f}, {timing.maximum:.1f}]"


def _print_results(results: list[BenchmarkResult]) -> None:
    print("\nGuardianRack Vision Benchmark")
    print("=" * 140)
    print(
        f"{'backend':<7} {'mask':<8} {'model_version':<30} {'load':>9} {'register':>18} "
        f"{'scan':>18} {'identify':>18} {'det':>3} {'best_sim':>9} "
        f"{'matched':>7} {'same':>8} {'diff':>8} {'gap':>8} status"
    )
    print("-" * 140)
    for result in results:
        same = "-" if result.same_pair is None else f"{result.same_pair:.4f}"
        diff = "-" if result.diff_pair is None else f"{result.diff_pair:.4f}"
        gap = "-"
        if result.same_pair is not None and result.diff_pair is not None:
            gap = f"{(result.same_pair - result.diff_pair):.4f}"
        best = "-" if result.best_scene_similarity is None else f"{result.best_scene_similarity:.4f}"
        detected = "-" if result.num_scene_detections is None else str(result.num_scene_detections)
        matched = "-" if result.matched_count is None else str(result.matched_count)
        print(
            f"{result.backend:<7} {result.mask:<8} {result.model_version:<30} {result.load_ms:>8.1f}ms "
            f"{_format_timing(result.register):>18} {_format_timing(result.scan):>18} "
            f"{_format_timing(result.identify):>18} {detected:>3} {best:>9} {matched:>7} "
            f"{same:>8} {diff:>8} {gap:>8} {result.error or 'ok'}"
        )
    print("\nDebug artifacts:")
    for result in results:
        if result.debug_dir:
            print(f"- {result.backend}+{result.mask}: {result.debug_dir}")


def main() -> int:
    config = get_config("benchmark", default={}) or {}
    register_image = _existing_path(config.get("register_image") or config.get("phone"))
    scene_image = _existing_path(config.get("scene_image") or config.get("scene"))
    same_pair_cfg = config.get("same_pair")
    diff_pair_cfg = config.get("diff_pair")
    same_pair = tuple(_existing_path(path) for path in same_pair_cfg) if same_pair_cfg else None
    diff_pair = tuple(_existing_path(path) for path in diff_pair_cfg) if diff_pair_cfg else None
    if not register_image and not scene_image and same_pair is None and diff_pair is None:
        raise SystemExit("[error] benchmark config needs register_image/scene_image or same_pair/diff_pair")

    yolo_cfg = config.get("yolo", {})
    yolo_weights = _existing_path(yolo_cfg.get("weights"))
    yolo_conf = yolo_cfg.get("conf")
    yolo_imgsz = yolo_cfg.get("imgsz")
    debug_dir_path = require_path(config.get("debug_dir", "vision/runs/benchmark_debug"))
    debug_dir_path.mkdir(parents=True, exist_ok=True)

    print("# Inputs")
    print(f"register_image: {register_image or '-'}")
    print(f"scene_image: {scene_image or '-'}")
    print(f"same_pair: {same_pair[0]} <-> {same_pair[1]}" if same_pair else "same_pair: -")
    print(f"diff_pair: {diff_pair[0]} <-> {diff_pair[1]}" if diff_pair else "diff_pair: -")

    results: list[BenchmarkResult] = []
    for backend in config.get("backends", ["clip"]):
        for mask in config.get("masks", ["none"]):
            results.append(_benchmark_one(
                backend=backend,
                mask=mask,
                register_image=register_image,
                scene_image=scene_image,
                same_pair=same_pair,
                diff_pair=diff_pair,
                repeat=max(1, int(config.get("repeat", 1))),
                warmup=bool(config.get("warmup", True)),
                threshold=float(config["threshold"]) if config.get("threshold") is not None else None,
                device=config.get("device", "cpu"),
                yolo_weights=yolo_weights,
                yolo_conf=float(yolo_conf) if yolo_conf is not None else None,
                yolo_imgsz=int(yolo_imgsz) if yolo_imgsz is not None else None,
                debug_dir=str(debug_dir_path),
            ))
    _print_results(results)
    return 0 if all(result.error is None for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

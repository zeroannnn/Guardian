from __future__ import annotations

import time
from typing import TYPE_CHECKING

from vision.pipeline_models import FrameDiff, TrackedUmbrella

if TYPE_CHECKING:
    from vision.pipeline import UmbrellaPipeline


def _iou(box_a: tuple[float, ...], box_b: tuple[float, ...]) -> float:
    x1 = max(box_a[0], box_b[0])
    y1 = max(box_a[1], box_b[1])
    x2 = min(box_a[2], box_b[2])
    y2 = min(box_a[3], box_b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    area_a = (box_a[2] - box_a[0]) * (box_a[3] - box_a[1])
    area_b = (box_b[2] - box_b[0]) * (box_b[3] - box_b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


class SceneTracker:
    def __init__(
        self,
        pipeline: UmbrellaPipeline,
        gallery: dict[str, list[float]] | None = None,
        iou_threshold: float = 0.30,
        match_threshold: float = 0.55,
        grace_frames: int = 2,
    ) -> None:
        self.pipeline = pipeline
        self.gallery = gallery or {}
        self.iou_threshold = iou_threshold
        self.match_threshold = match_threshold
        self.grace_frames = grace_frames
        self._tracks: list[TrackedUmbrella] = []
        self._missing_counts: dict[int, int] = {}
        self._next_id = 1
        self._frame_number = 0

    def _assign_track_id(self) -> int:
        track_id = self._next_id
        self._next_id += 1
        return track_id

    def update(self, image: str) -> FrameDiff:
        t0 = time.time()
        self._frame_number += 1
        scan = self.pipeline.scan_and_identify(image, self.gallery, threshold=self.match_threshold)

        prev_tracks = list(self._tracks)
        matched_prev: set[int] = set()
        matched_curr: set[int] = set()
        pairs: list[tuple[float, int, int]] = []

        for prev_index, prev_track in enumerate(prev_tracks):
            for curr_index, current in enumerate(scan.umbrellas):
                iou = _iou(prev_track.detection.bbox, current.detection.bbox)
                if iou >= self.iou_threshold:
                    pairs.append((iou, prev_index, curr_index))
        pairs.sort(key=lambda item: item[0], reverse=True)

        new_tracks: list[TrackedUmbrella] = []
        for _, prev_index, curr_index in pairs:
            if prev_index in matched_prev or curr_index in matched_curr:
                continue
            matched_prev.add(prev_index)
            matched_curr.add(curr_index)
            current = scan.umbrellas[curr_index]
            previous = prev_tracks[prev_index]
            previous.detection = current.detection
            previous.embedding = current.embedding
            previous.matched_user_id = current.best_match_id
            previous.matched_score = current.best_match_score
            previous.frames_seen += 1
            new_tracks.append(previous)
            self._missing_counts.pop(previous.track_id, None)

        added: list[TrackedUmbrella] = []
        for curr_index, current in enumerate(scan.umbrellas):
            if curr_index in matched_curr:
                continue
            track = TrackedUmbrella(
                track_id=self._assign_track_id(),
                detection=current.detection,
                embedding=current.embedding,
                matched_user_id=current.best_match_id,
                matched_score=current.best_match_score,
            )
            added.append(track)
            new_tracks.append(track)

        removed: list[TrackedUmbrella] = []
        for prev_index, previous in enumerate(prev_tracks):
            if prev_index in matched_prev:
                continue
            missing = self._missing_counts.get(previous.track_id, 0) + 1
            if missing >= self.grace_frames:
                removed.append(previous)
                self._missing_counts.pop(previous.track_id, None)
            else:
                self._missing_counts[previous.track_id] = missing
                new_tracks.append(previous)

        persisted = [track for track in new_tracks if track not in added]
        self._tracks = new_tracks
        return FrameDiff(
            added=added,
            removed=removed,
            persisted=persisted,
            all_current=new_tracks,
            frame_number=self._frame_number,
            latency_ms=round((time.time() - t0) * 1000, 1),
        )

    def reset(self) -> None:
        self._tracks.clear()
        self._missing_counts.clear()
        self._frame_number = 0
        self._next_id = 1

"""Stage: raw 16:9 clip → face-tracked 9:16 `clips/<n>_vertical.mp4`.

1. Analyse: decode every frame, score shot changes on a tiny grayscale thumbnail, and run
   face detection on ~`sample_fps` frames per second.
2. Plan, per shot (camera cuts reset tracking, so the crop never pans across a cut):
   - group the shot's faces by horizontal position and follow the largest, most central one;
   - if that face barely moves, use one static crop (zero jitter); otherwise follow it with
     a dead-zone (small head movements are ignored) plus smoothing and a speed limit;
   - a shot with no faces gets a centre crop.
3. Render: ffmpeg crops with an x position updated per frame via `sendcmd`, then scales to
   the output size. A clip with no faces at all can use a blurred-background letterbox.
"""

import itertools
import json
import logging
import statistics
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from clipforge import ffmpeg
from clipforge.config import Settings
from clipforge.models import ClipSpec

log = logging.getLogger(__name__)

ALGO_VERSION = 1  # bump to invalidate cached crop plans when the algorithm changes


# --- Data ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Face:
    """A detected face in source pixels (centre x/y, width, height) with confidence."""

    cx: float
    cy: float
    w: float
    h: float
    score: float = 1.0

    @property
    def area(self) -> float:
        return self.w * self.h


@dataclass
class Sample:
    frame: int
    faces: list[Face]


@dataclass
class Analysis:
    width: int
    height: int
    fps: float
    n_frames: int
    cut_scores: list[float]  # cut_scores[i]: change between frame i-1 and i (0 for i=0)
    samples: list[Sample]


@dataclass
class ShotPlan:
    start: int  # first frame
    end: int  # one past the last frame
    mode: str  # "static" | "track" | "center"
    xs: list[int] = field(default_factory=list)  # crop left edge per frame in this shot


@dataclass
class CropPlan:
    crop_w: int
    crop_h: int
    fps: float
    shots: list[ShotPlan]
    letterbox: bool = False

    def frame_xs(self) -> list[int]:
        return [x for s in self.shots for x in s.xs]


class FaceDetector(Protocol):
    def detect(self, frame_bgr: Any) -> list[Face]: ...


# --- Shot detection --------------------------------------------------------------------


def detect_cuts(scores: list[float], *, threshold: float, min_shot_frames: int) -> list[int]:
    """Frame indices where a new shot starts (always includes 0).

    `scores[i]` is the visual change from frame i-1 to i. A cut is a score above
    `threshold` that also stands out from its neighbours (so fast motion doesn't count).
    """
    cuts = [0]
    for i in range(1, len(scores)):
        s = scores[i]
        if s < threshold:
            continue
        neighbours = scores[max(1, i - 3) : i] + scores[i + 1 : i + 4]
        local = statistics.median(neighbours) if neighbours else 0.0
        if s < 3 * local:
            continue
        if i - cuts[-1] < min_shot_frames:
            continue
        cuts.append(i)
    return cuts


# --- Target selection --------------------------------------------------------------------


def _cluster(faces: list[Face], gap: float) -> list[list[Face]]:
    """1-D clustering of faces by centre x: a new cluster starts after a gap > `gap` px."""
    clusters: list[list[Face]] = []
    for f in sorted(faces, key=lambda f: f.cx):
        if clusters and f.cx - clusters[-1][-1].cx <= gap:
            clusters[-1].append(f)
        else:
            clusters.append([f])
    return clusters


def target_track(samples: list[Sample], width: int) -> list[float | None]:
    """Per sample, the centre x of the face to follow (None where it isn't visible).

    The followed person is the position cluster with the most face area over the shot,
    weighted towards the centre of the frame: "largest, most central face", but decided
    per shot rather than per frame so the crop doesn't flip between two people.
    """
    all_faces = [f for s in samples for f in s.faces]
    if not all_faces:
        return [None] * len(samples)
    clusters = _cluster(all_faces, gap=width * 0.12)

    def weight(c: list[Face]) -> float:
        mean_x = statistics.fmean(f.cx for f in c)
        centrality = 1 - 0.5 * abs(mean_x - width / 2) / (width / 2)
        return sum(f.area * f.score for f in c) * centrality

    best = max(clusters, key=weight)
    lo, hi = min(f.cx for f in best), max(f.cx for f in best)
    track: list[float | None] = []
    for s in samples:
        mine = [f for f in s.faces if lo <= f.cx <= hi]
        track.append(max(mine, key=lambda f: f.area).cx if mine else None)
    return track


def _fill_gaps(values: list[float | None]) -> list[float]:
    """Linear interpolation between known values; hold the edge values outward."""
    known = [i for i, v in enumerate(values) if v is not None]
    out: list[float] = []
    for i, v in enumerate(values):
        if v is not None:
            out.append(v)
            continue
        before = max((k for k in known if k < i), default=None)
        after = min((k for k in known if k > i), default=None)
        if before is None:
            out.append(values[after])  # type: ignore[arg-type,index]
        elif after is None:
            out.append(values[before])  # type: ignore[arg-type]
        else:
            a, b = values[before], values[after]
            out.append(a + (b - a) * (i - before) / (after - before))  # type: ignore[operator]
    return out


# --- Path planning ---------------------------------------------------------------------


def follow(
    targets: list[float], *, deadzone: float, alpha: float, max_step: float, warmup: int = 1
) -> list[float]:
    """Camera centre per sample: ignore movement inside the dead-zone, then ease
    (exponential smoothing) towards the target, moving at most `max_step` per sample.

    The camera starts at the centre of the first `warmup` samples (midpoint of the 25th and
    75th percentiles: robust to outliers), so a first sample caught mid head-sway doesn't
    bias the whole shot.
    """
    first = targets[: max(1, warmup)]
    if len(first) >= 2:
        q1, _, q3 = statistics.quantiles(first, n=4)
        cam = goal = (q1 + q3) / 2
    else:
        cam = goal = first[0]
    path = []
    for t in targets:
        if abs(t - goal) > deadzone:
            # Re-aim only far enough to bring the face back inside the dead-zone.
            goal = t - deadzone if t > goal else t + deadzone
        step = alpha * (goal - cam)
        cam += max(-max_step, min(max_step, step))
        path.append(cam)
    return path


def _to_frames(sample_frames: list[int], values: list[float], start: int, end: int) -> list[float]:
    """Linearly interpolate per-sample values onto every frame in [start, end)."""
    out = []
    j = 0
    for f in range(start, end):
        while j + 1 < len(sample_frames) and sample_frames[j + 1] <= f:
            j += 1
        if f <= sample_frames[0]:
            out.append(values[0])
        elif j + 1 >= len(sample_frames):
            out.append(values[-1])
        else:
            f0, f1 = sample_frames[j], sample_frames[j + 1]
            out.append(values[j] + (values[j + 1] - values[j]) * (f - f0) / (f1 - f0))
    return out


def plan_shot(
    samples: list[Sample],
    start: int,
    end: int,
    *,
    width: int,
    crop_w: int,
    settings: Settings,
    sample_fps: float,
) -> ShotPlan:
    def clamp_left(cx: float) -> int:
        return round(min(max(cx - crop_w / 2, 0), width - crop_w))

    track = target_track(samples, width) if samples else []
    if not samples or all(t is None for t in track):
        return ShotPlan(start, end, "center", [clamp_left(width / 2)] * (end - start))

    targets = _fill_gaps(track)
    seen = [t for t in track if t is not None]
    deciles = statistics.quantiles(seen, n=10) if len(seen) >= 2 else [seen[0], seen[0]]
    spread = deciles[-1] - deciles[0]  # p90 - p10: ignores a stray detection or two
    if spread <= crop_w * settings.reframe_static_spread:
        return ShotPlan(start, end, "static", [clamp_left(statistics.median(seen))] * (end - start))

    path = follow(
        targets,
        deadzone=crop_w * settings.reframe_deadzone,
        alpha=settings.reframe_smoothing,
        max_step=crop_w * settings.reframe_max_speed / sample_fps,
        warmup=max(1, round(sample_fps)),
    )
    per_frame = _to_frames([s.frame for s in samples], path, start, end)
    return ShotPlan(start, end, "track", [clamp_left(x) for x in per_frame])


def plan_crop(analysis: Analysis, settings: Settings) -> CropPlan:
    a = analysis
    crop_h = a.height - a.height % 2
    crop_w = min(a.width, round(crop_h * 9 / 16))
    crop_w -= crop_w % 2
    sample_fps = settings.reframe_sample_fps
    cuts = detect_cuts(
        a.cut_scores,
        threshold=settings.reframe_cut_threshold,
        min_shot_frames=max(1, int(a.fps * 0.5)),
    )
    bounds = [*cuts, a.n_frames]
    shots = []
    for start, end in itertools.pairwise(bounds):
        in_shot = [s for s in a.samples if start <= s.frame < end]
        shots.append(
            plan_shot(in_shot, start, end, width=a.width, crop_w=crop_w,
                      settings=settings, sample_fps=sample_fps)
        )  # fmt: skip
    no_faces = all(s.mode == "center" for s in shots)
    letterbox = no_faces and settings.reframe_fallback == "blur"
    return CropPlan(crop_w=crop_w, crop_h=crop_h, fps=a.fps, shots=shots, letterbox=letterbox)


# --- Analysis (OpenCV + YuNet) -----------------------------------------------------------


def analyze(video: Path, detector: FaceDetector, sample_fps: float) -> Analysis:
    import cv2
    import numpy as np

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV cannot open {video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    every = max(1, round(fps / sample_fps))
    scores: list[float] = []
    samples: list[Sample] = []
    prev_thumb = prev_hist = None
    i = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            thumb = cv2.resize(gray, (64, 36), interpolation=cv2.INTER_AREA).astype(np.float32)
            hist = cv2.calcHist([gray], [0], None, [32], [0, 256])
            cv2.normalize(hist, hist)
            if prev_thumb is None:
                scores.append(0.0)
            else:
                pixel = float(np.mean(np.abs(thumb - prev_thumb))) / 255.0
                hist_d = float(cv2.compareHist(prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA))
                scores.append(pixel + hist_d)
            prev_thumb, prev_hist = thumb, hist
            if i % every == 0:
                samples.append(Sample(frame=i, faces=detector.detect(frame)))
            i += 1
    finally:
        cap.release()
    return Analysis(width, height, fps, i, scores, samples)


YUNET_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"


def ensure_face_model(models_dir: Path) -> Path:
    """Download the YuNet face model once (230 KB) and verify its checksum."""
    import hashlib
    import urllib.request

    path = models_dir / "face_detection_yunet_2023mar.onnx"
    if path.exists():
        return path
    models_dir.mkdir(parents=True, exist_ok=True)
    log.info("reframe: downloading face model to %s", path)
    with urllib.request.urlopen(YUNET_URL, timeout=60) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != YUNET_SHA256:
        raise RuntimeError(f"face model checksum mismatch ({digest}); not using it")
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return path


class YuNetFaceDetector:
    """OpenCV's YuNet detector: handles profile views and small faces, ~6 ms per 640px frame."""

    def __init__(
        self, model_path: Path, min_confidence: float = 0.6, analysis_width: int = 640
    ) -> None:
        import cv2

        self._cv2 = cv2
        self._width = analysis_width
        self._det = cv2.FaceDetectorYN.create(
            str(model_path), "", (analysis_width, analysis_width), min_confidence
        )

    def detect(self, frame_bgr: Any) -> list[Face]:
        cv2 = self._cv2
        h, w = frame_bgr.shape[:2]
        scale = self._width / w
        small_h = round(h * scale)
        small = cv2.resize(frame_bgr, (self._width, small_h), interpolation=cv2.INTER_AREA)
        self._det.setInputSize((self._width, small_h))
        _, rows = self._det.detect(small)
        if rows is None:
            return []
        # Each row: x, y, w, h, 5 landmark pairs, score (in analysis-frame pixels).
        return [
            Face(
                cx=(r[0] + r[2] / 2) / scale,
                cy=(r[1] + r[3] / 2) / scale,
                w=r[2] / scale,
                h=r[3] / scale,
                score=float(r[14]),
            )
            for r in rows
        ]


# --- Render ------------------------------------------------------------------------------


def sendcmd_script(plan: CropPlan) -> str:
    """One `crop x` command each time the left edge changes (applied half a frame early)."""
    lines = []
    last = None
    for i, x in enumerate(plan.frame_xs()):
        if x != last:
            t = max(0.0, (i - 0.5) / plan.fps)
            lines.append(f"{t:.4f} crop x {x};")
            last = x
    return "\n".join(lines) + "\n"


def render(raw: Path, dst: Path, plan: CropPlan, out_w: int, out_h: int) -> Path:
    cmd_file = dst.with_suffix(".cmd")
    if plan.letterbox:
        vf = (
            f"split[a][b];[a]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h},boxblur=20:2[bg];[b]scale={out_w}:-2[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    else:
        cmd_file.write_text(sendcmd_script(plan), encoding="utf-8")
        x0 = plan.frame_xs()[0] if plan.frame_xs() else 0
        vf = (
            f"sendcmd=f={cmd_file.name},crop=w={plan.crop_w}:h={plan.crop_h}:x={x0}:y=0,"
            f"scale={out_w}:{out_h}:flags=lanczos,setsar=1"
        )
    ffmpeg.filter_video(raw, dst, vf, cwd=dst.parent)
    return dst


# --- Stage entry point -------------------------------------------------------------------


def vertical_path(job_dir: Path, index: int) -> Path:
    return job_dir / "clips" / f"{index:02d}_vertical.mp4"


def plan_path(job_dir: Path, index: int) -> Path:
    return job_dir / "clips" / f"{index:02d}_crop.json"


def _params(settings: Settings) -> dict[str, Any]:
    keys = [k for k in Settings.model_fields if k.startswith("reframe_") or k.startswith("output_")]
    return {"algo": ALGO_VERSION, **{k: getattr(settings, k) for k in keys}}


def reframe_clips(
    clips: list[ClipSpec],
    job_dir: Path,
    settings: Settings,
    *,
    detector: FaceDetector | None = None,
    force: bool = False,
) -> list[ClipSpec]:
    out: list[ClipSpec] = []
    params = _params(settings)
    for clip in clips:
        raw = clip.raw_path
        if raw is None or not raw.exists():
            raise FileNotFoundError(f"clip {clip.index}: raw cut missing ({raw})")
        dst = vertical_path(job_dir, clip.index)
        pfile = plan_path(job_dir, clip.index)
        cached = (
            pfile.exists()
            and dst.exists()
            and dst.stat().st_mtime >= raw.stat().st_mtime
            and json.loads(pfile.read_text(encoding="utf-8")).get("params") == params
        )
        if cached and not force:
            log.info("reframe: cached %s", dst.name)
        else:
            if detector is None:
                detector = YuNetFaceDetector(
                    ensure_face_model(settings.models_dir),
                    settings.reframe_min_face_confidence,
                )
            analysis = analyze(raw, detector, settings.reframe_sample_fps)
            plan = plan_crop(analysis, settings)
            modes = [s.mode for s in plan.shots]
            log.info(
                "reframe: %s %d shots (%s)%s", dst.name, len(plan.shots),
                ", ".join(f"{m}:{modes.count(m)}" for m in sorted(set(modes))),
                " -> blurred letterbox" if plan.letterbox else "",
            )  # fmt: skip
            dst.parent.mkdir(parents=True, exist_ok=True)
            render(raw, dst, plan, settings.output_width, settings.output_height)
            summary = {
                "params": params,
                "crop_w": plan.crop_w,
                "letterbox": plan.letterbox,
                "shots": [
                    {k: v for k, v in asdict(s).items() if k != "xs"}
                    | {"x_first": s.xs[0] if s.xs else None,
                       "x_min": min(s.xs, default=None), "x_max": max(s.xs, default=None)}
                    for s in plan.shots
                ],
            }  # fmt: skip
            pfile.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        out.append(clip.model_copy(update={"vertical_path": dst}))
    return out

import itertools
from pathlib import Path

import pytest

from clipforge import cut, ffmpeg, reframe
from clipforge.config import Settings
from clipforge.models import Highlight, Transcript
from clipforge.reframe import Analysis, Face, Sample

W, H, FPS = 1920, 1080, 25.0
CROP_W = 608  # 1080 * 9/16, even


def face(cx: float, size: float = 150) -> Face:
    return Face(cx=cx, cy=400, w=size, h=size, score=0.9)


def analysis(xs: list[float | None], *, cut_at: list[int] = (), every: int = 5) -> Analysis:
    """One sample every `every` frames; a face at x (or none), plus hard cuts."""
    n = len(xs) * every
    scores = [0.01] * n
    for c in cut_at:
        scores[c] = 0.8
    samples = [Sample(i * every, [face(x)] if x is not None else []) for i, x in enumerate(xs)]
    return Analysis(W, H, FPS, n, scores, samples)


# --- cuts ------------------------------------------------------------------------------


def test_detect_cuts_finds_spikes_only() -> None:
    scores = [0.0] + [0.01] * 49 + [0.5] + [0.01] * 49
    assert reframe.detect_cuts(scores, threshold=0.1, min_shot_frames=12) == [0, 50]


def test_detect_cuts_ignores_sustained_motion() -> None:
    scores = [0.0] + [0.2] * 99  # fast motion: high but not a spike
    assert reframe.detect_cuts(scores, threshold=0.1, min_shot_frames=12) == [0]


def test_detect_cuts_enforces_min_shot_length() -> None:
    scores = [0.01] * 100
    scores[40] = scores[44] = 0.6
    assert reframe.detect_cuts(scores, threshold=0.1, min_shot_frames=12) == [0, 40]


# --- target choice ---------------------------------------------------------------------


def test_follows_largest_most_central_person_consistently() -> None:
    # Two people every sample; the one at 1200 is bigger. Never flip between them.
    samples = [Sample(i * 5, [face(500, 120), face(1200, 180)]) for i in range(10)]
    assert reframe.target_track(samples, W) == [1200] * 10


def test_track_has_gaps_where_the_person_is_missing() -> None:
    samples = [Sample(0, [face(900)]), Sample(5, []), Sample(10, [face(910)])]
    assert reframe.target_track(samples, W) == [900, None, 910]


def test_fill_gaps_interpolates_and_holds() -> None:
    assert reframe._fill_gaps([None, 10, None, 30, None]) == [10, 10, 20, 30, 30]


# --- planning --------------------------------------------------------------------------


def test_still_speaker_gets_one_static_crop(settings: Settings) -> None:
    xs = [1000 + (i % 3) * 10 for i in range(30)]  # tiny head movement
    plan = reframe.plan_crop(analysis(xs), settings)
    assert [s.mode for s in plan.shots] == ["static"]
    assert len(set(plan.frame_xs())) == 1
    assert plan.frame_xs()[0] == round(1010 - CROP_W / 2)


def test_moving_speaker_is_followed_smoothly(settings: Settings) -> None:
    xs = [600 + i * 25 for i in range(40)]  # walks steadily to the right
    plan = reframe.plan_crop(analysis(xs), settings)
    assert plan.shots[0].mode == "track"
    path = plan.frame_xs()
    assert path[-1] > path[0] + 300
    max_per_frame = CROP_W * settings.reframe_max_speed / FPS + 1
    assert max(abs(b - a) for a, b in itertools.pairwise(path)) <= max_per_frame


def test_jitter_inside_deadzone_does_not_move_camera(settings: Settings) -> None:
    # Alternating +/-40 px: spread is large enough to "track",
    # but every move stays inside the dead-zone, so the camera holds still.
    xs = [1000 + (40 if i % 2 else -40) for i in range(40)]
    s = settings.model_copy(update={"reframe_static_spread": 0.05})
    plan = reframe.plan_crop(analysis(xs), s)
    assert plan.shots[0].mode == "track"
    assert max(plan.frame_xs()) - min(plan.frame_xs()) <= 2


def test_camera_cut_resets_tracking_without_panning(settings: Settings) -> None:
    xs = [500] * 20 + [1400] * 20  # shot 1: person on the left, shot 2: on the right
    plan = reframe.plan_crop(analysis(xs, cut_at=[100]), settings)
    assert [(s.start, s.mode) for s in plan.shots] == [(0, "static"), (100, "static")]
    path = plan.frame_xs()
    assert path[99] == round(500 - CROP_W / 2) and path[100] == round(1400 - CROP_W / 2)


def test_shot_without_faces_is_centre_cropped(settings: Settings) -> None:
    plan = reframe.plan_crop(analysis([None] * 20), settings)
    assert plan.shots[0].mode == "center"
    assert set(plan.frame_xs()) == {(W - CROP_W) // 2}
    assert not plan.letterbox
    blur = settings.model_copy(update={"reframe_fallback": "blur"})
    assert reframe.plan_crop(analysis([None] * 20), blur).letterbox


def test_crop_is_clamped_to_frame(settings: Settings) -> None:
    plan = reframe.plan_crop(analysis([20] * 10 + [1900] * 10, cut_at=[50]), settings)
    xs = plan.frame_xs()
    assert min(xs) == 0 and max(xs) == W - CROP_W


def test_sendcmd_only_emits_changes() -> None:
    plan = reframe.CropPlan(
        crop_w=CROP_W, crop_h=H, fps=25,
        shots=[reframe.ShotPlan(0, 3, "static", [10, 10, 10]),
               reframe.ShotPlan(3, 5, "static", [500, 500])],
    )  # fmt: skip
    assert reframe.sendcmd_script(plan) == "0.0000 crop x 10;\n0.1000 crop x 500;\n"


# --- render ------------------------------------------------------------------------------


class FakeDetector:
    """A 'face' that is on the right of frame for the first half, then the left."""

    def __init__(self, n_frames_half: int) -> None:
        self.calls = 0
        self.half = n_frames_half

    def detect(self, frame) -> list[Face]:
        self.calls += 1
        w = frame.shape[1]
        return [face(w * (0.75 if self.calls <= self.half else 0.25), size=w * 0.08)]


def test_reframe_renders_vertical_and_caches(
    sample_video: Path, transcript_30s: Transcript, settings: Settings, tmp_path: Path
) -> None:
    h = Highlight(start=5, end=14.8, title="t", hook="h", score=50, reason="r")
    specs = cut.cut_clips(sample_video, [h], transcript_30s, tmp_path)
    det = FakeDetector(n_frames_half=10_000)
    out = reframe.reframe_clips(specs, tmp_path, settings, detector=det)
    vert = out[0].vertical_path
    assert vert is not None and vert.exists()
    assert ffmpeg.video_size(vert) == (1080, 1920)
    assert ffmpeg.duration(vert) == pytest.approx(ffmpeg.duration(specs[0].raw_path), abs=0.1)
    assert det.calls > 0
    assert reframe.plan_path(tmp_path, 1).exists()

    calls = det.calls
    reframe.reframe_clips(specs, tmp_path, settings, detector=det)
    assert det.calls == calls  # cached: no re-analysis


def test_letterbox_fallback_renders(
    sample_video: Path, transcript_30s: Transcript, settings: Settings, tmp_path: Path
) -> None:
    class NoFaces:
        def detect(self, frame) -> list[Face]:
            return []

    h = Highlight(start=0, end=9.8, title="t", hook="h", score=50, reason="r")
    specs = cut.cut_clips(sample_video, [h], transcript_30s, tmp_path)
    blur = settings.model_copy(update={"reframe_fallback": "blur"})
    out = reframe.reframe_clips(specs, tmp_path, blur, detector=NoFaces())
    assert ffmpeg.video_size(out[0].vertical_path) == (1080, 1920)

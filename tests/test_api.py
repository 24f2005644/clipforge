import contextlib
import importlib
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import db as api_db
from api import worker
from api.main import create_app
from clipforge import ffmpeg, pipeline
from clipforge.config import get_settings
from clipforge.models import ClipSpec, Highlight, Transcript
from tests.conftest import FakeChat


def run_inline(func: str, *args) -> str:
    """Stand-in for RQ: import the task by dotted path and run it now."""
    module, name = func.rsplit(".", 1)
    # The task records failures in the DB, like a real worker would.
    with contextlib.suppress(Exception):
        getattr(importlib.import_module(module), name)(*args)
    return "inline"


@pytest.fixture
def client(tmp_path: Path, monkeypatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("REFRAME_ENABLED", "false")  # no model download in tests
    get_settings.cache_clear()
    api_db.reset_engine()
    app = create_app()
    app.dependency_overrides[worker.get_enqueuer] = lambda: run_inline
    with TestClient(app) as c:
        yield c
    api_db.reset_engine()
    get_settings.cache_clear()


def fake_result(job_id: str, n: int = 2) -> pipeline.PipelineResult:
    job_dir = get_settings().job_dir(job_id)
    clips = []
    for i in range(1, n + 1):
        final = job_dir / "clips" / f"{i:02d}_final.mp4"
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b"fake mp4")
        h = Highlight(
            start=i * 30, end=i * 30 + 25, title=f"Clip {i}", hook="h", score=90 - i, reason="r"
        )
        clips.append(
            ClipSpec(index=i, start=h.start - 0.1, end=h.end + 0.1, highlight=h,
                     source=job_dir / "source.mp4", final_path=final)
        )  # fmt: skip
    return pipeline.PipelineResult(job_id=job_id, job_dir=job_dir, clips=clips)


# --- jobs --------------------------------------------------------------------------------


def test_create_job_runs_pipeline_and_lists_clips(client: TestClient, monkeypatch) -> None:
    calls = {}

    def fake_run(source, *, n, max_len, job_id, progress_cb):
        calls.update(source=source, n=n, max_len=max_len)
        progress_cb("transcribe", 0.3)
        return fake_result(job_id)

    monkeypatch.setattr(worker.pipeline, "run", fake_run)
    r = client.post("/jobs", json={"source": "https://youtu.be/abc", "n": 5, "max_len": 45})
    assert r.status_code == 202
    job_id = r.json()["id"]
    assert calls == {"source": "https://youtu.be/abc", "n": 5, "max_len": 45}

    job = client.get(f"/jobs/{job_id}").json()
    assert job["status"] == "done" and job["progress"] == 1.0
    assert [c["title"] for c in job["clips"]] == ["Clip 1", "Clip 2"]
    clip = job["clips"][0]
    assert (
        clip["start"] == 30
        and clip["duration"] == 25
        and clip["file_url"] == f"/clips/{clip['id']}/file"
    )

    listed = client.get("/jobs").json()
    assert [j["id"] for j in listed] == [job_id] and listed[0]["clips"] == []


def test_job_defaults_come_from_settings(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(worker.pipeline, "run", lambda source, **kw: fake_result(kw["job_id"]))
    job = client.post("/jobs", json={"source": "https://youtu.be/abc"}).json()
    assert job["n"] == get_settings().num_clips and job["max_len"] == get_settings().max_clip_len


def test_failed_pipeline_marks_job_failed(client: TestClient, monkeypatch) -> None:
    def boom(source, **kw):
        raise RuntimeError("GROQ_API_KEY is not set")

    monkeypatch.setattr(worker.pipeline, "run", boom)
    job_id = client.post("/jobs", json={"source": "https://youtu.be/abc"}).json()["id"]
    job = client.get(f"/jobs/{job_id}").json()
    assert job["status"] == "failed" and "GROQ_API_KEY" in job["error"]


@pytest.mark.parametrize(
    "body",
    [{"source": "/etc/passwd"}, {"source": "file:///etc/passwd"}, {"source": "https://x", "n": 0},
     {"source": "https://x", "max_len": 5}],
)  # fmt: skip
def test_create_job_validates_input(client: TestClient, body: dict) -> None:
    assert client.post("/jobs", json=body).status_code == 422


def test_unknown_job_is_404(client: TestClient) -> None:
    assert client.get("/jobs/nope").status_code == 404


# --- uploads -----------------------------------------------------------------------------


def test_upload_saves_file_under_data_and_queues(client: TestClient, monkeypatch) -> None:
    seen = {}
    monkeypatch.setattr(
        worker.pipeline,
        "run",
        lambda source, **kw: seen.setdefault("src", source) and fake_result(kw["job_id"]),
    )
    r = client.post(
        "/jobs/upload",
        files={"file": ("../../evil name.mp4", b"\x00" * 100, "video/mp4")},
        data={"n": "3"},
    )
    assert r.status_code == 202 and r.json()["n"] == 3
    saved = Path(seen["src"])
    assert saved.parent == get_settings().data_dir / "uploads" and saved.suffix == ".mp4"
    assert "evil" not in saved.name and saved.read_bytes() == b"\x00" * 100


def test_upload_rejects_non_video_and_empty(client: TestClient) -> None:
    r = client.post("/jobs/upload", files={"file": ("notes.txt", b"hi", "text/plain")})
    assert r.status_code == 415
    r = client.post("/jobs/upload", files={"file": ("a.mp4", b"", "video/mp4")})
    assert r.status_code == 400


def test_upload_size_limit(client: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("UPLOAD_MAX_MB", "1")
    get_settings.cache_clear()
    r = client.post("/jobs/upload", files={"file": ("big.mp4", b"\x00" * 1_500_000, "video/mp4")})
    assert r.status_code == 413
    assert list((get_settings().data_dir / "uploads").iterdir()) == []


# --- clips -------------------------------------------------------------------------------


@pytest.fixture
def done_job(client: TestClient, monkeypatch) -> dict:
    monkeypatch.setattr(worker.pipeline, "run", lambda source, **kw: fake_result(kw["job_id"]))
    job_id = client.post("/jobs", json={"source": "https://youtu.be/abc"}).json()["id"]
    return client.get(f"/jobs/{job_id}").json()


def test_download_clip_file(client: TestClient, done_job: dict) -> None:
    clip = done_job["clips"][0]
    r = client.get(clip["file_url"])
    assert r.status_code == 200 and r.content == b"fake mp4"
    assert r.headers["content-type"] == "video/mp4"


def test_trim_rerenders_only_that_clip(client: TestClient, done_job: dict, monkeypatch) -> None:
    calls = []

    def fake_rerender(job_dir, index, *, start, end):
        calls.append((index, start, end))
        out = fake_result(done_job["id"]).clips[index - 1]
        return out.model_copy(
            update={"highlight": out.highlight.model_copy(update={"start": start, "end": end})}
        )

    monkeypatch.setattr(worker.pipeline, "rerender_clip", fake_rerender)
    clip = done_job["clips"][1]
    r = client.patch(f"/clips/{clip['id']}", json={"start": clip["start"] - 0.5})
    assert r.status_code == 202
    assert calls == [(2, clip["start"] - 0.5, clip["end"])]
    after = client.get(f"/clips/{clip['id']}").json()
    assert after["status"] == "ready" and after["start"] == clip["start"] - 0.5
    other = client.get(f"/clips/{done_job['clips'][0]['id']}").json()
    assert other["start"] == done_job["clips"][0]["start"]


@pytest.mark.parametrize("body", [{"start": 100, "end": 90}, {"end": 1000}, {"start": -1}])
def test_trim_validation(client: TestClient, done_job: dict, body: dict) -> None:
    assert client.patch(f"/clips/{done_job['clips'][0]['id']}", json=body).status_code == 422


def test_failed_rerender_keeps_old_times(client: TestClient, done_job: dict, monkeypatch) -> None:
    def boom(*a, **kw):
        raise ValueError("invalid span")

    monkeypatch.setattr(worker.pipeline, "rerender_clip", boom)
    clip = done_job["clips"][0]
    client.patch(f"/clips/{clip['id']}", json={"end": clip["end"] + 1})
    after = client.get(f"/clips/{clip['id']}").json()
    assert after["status"] == "failed" and "invalid span" in after["error"]
    assert after["end"] == clip["end"] and after["file_url"] is None


def test_unknown_clip_is_404(client: TestClient) -> None:
    assert client.get("/clips/999").status_code == 404
    assert client.patch("/clips/999", json={"end": 50}).status_code == 404


def test_health(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["db"] == "ok" and "redis" in body


# --- end to end through the API (real ffmpeg, mocked Groq) --------------------------------


@pytest.mark.slow
def test_upload_to_trimmed_clip_end_to_end(
    client: TestClient, sample_video: Path, transcript_30s: Transcript, monkeypatch
) -> None:
    from clipforge import llm, transcribe

    monkeypatch.setattr(transcribe, "_transcribe_groq", lambda video, job_dir, s: transcript_30s)
    pick = {"start": 0, "end": 24.8, "title": "A", "hook": "h", "score": 80, "reason": "r"}
    reply = json.dumps({"highlights": [pick]})
    monkeypatch.setattr(llm, "get_chat_client", lambda s: FakeChat(reply))
    monkeypatch.setattr("clipforge.pipeline.get_chat_client", lambda s: FakeChat(reply))

    with sample_video.open("rb") as f:
        job = client.post("/jobs/upload", files={"file": ("talk.mp4", f, "video/mp4")}).json()
    job = client.get(f"/jobs/{job['id']}").json()
    assert job["status"] == "done", job["error"]
    clip = job["clips"][0]
    first = client.get(clip["file_url"]).content
    assert len(first) > 10_000

    r = client.patch(f"/clips/{clip['id']}", json={"start": 5.0, "end": 14.8})
    assert r.status_code == 202
    after = client.get(f"/clips/{clip['id']}").json()
    assert after["status"] == "ready", after["error"]
    path = get_settings().job_dir(job["id"]) / "clips" / "01_final.mp4"
    assert ffmpeg.duration(path) == pytest.approx(14.8 - 5.0 + 0.15, abs=0.2)

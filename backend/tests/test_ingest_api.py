"""API tests for repo ingestion: POST /repos and GET /repos/{job_id}."""

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture()
def sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "app.py").write_text("print('v1')\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    (repo / "app.py").write_text("print('v1')\nprint('v2')\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "second commit")
    return repo


def test_ingest_accepts_repo_and_reports_progress(sample_repo: Path):
    resp = client.post("/repos", json={"repo_url": str(sample_repo), "max_commits": 10})
    assert resp.status_code == 202
    body = resp.json()
    assert body["job_id"]
    assert body["status"] == "queued"

    status = client.get(f"/repos/{body['job_id']}").json()
    assert status["status"] == "ready"
    assert status["commits_parsed"] == 2
    assert status["repo_id"]
    assert status["error"] is None
    # v2 item 3 slice 1: the status endpoint reports per-stage progress.
    assert status["stages"] == [
        {"name": "clone", "status": "done", "error": None},
        {"name": "parse", "status": "done", "error": None},
    ]


def test_second_ingest_of_same_url_reuses_repo_id_and_adds_only_new_commits(
        sample_repo: Path):
    """v2 item 2 slice 2: a second ingest of the same URL fetches only
    the commits after the stored HEAD and extends the same repo id, so
    the timeline shows old and new commits under one repo id. A third
    ingest with nothing new is a no-op under the same id."""
    first = client.post("/repos", json={"repo_url": str(sample_repo),
                                        "max_commits": 10})
    assert first.status_code == 202
    first_status = client.get(f"/repos/{first.json()['job_id']}").json()
    assert first_status["status"] == "ready"
    assert first_status["commits_parsed"] == 2
    repo_id = first_status["repo_id"]

    (sample_repo / "extra.py").write_text("x = 2\n")
    _git(sample_repo, "add", ".")
    _git(sample_repo, "commit", "-m", "add extra")

    second = client.post("/repos", json={"repo_url": str(sample_repo),
                                         "max_commits": 10})
    assert second.status_code == 202
    second_status = client.get(f"/repos/{second.json()['job_id']}").json()
    assert second_status["status"] == "ready"
    assert second_status["repo_id"] == repo_id
    assert second_status["commits_parsed"] == 1  # only the new commit
    # v2 item 3 slice 1: an incremental run reports the fetch stage,
    # not a second clone.
    assert second_status["stages"] == [
        {"name": "fetch", "status": "done", "error": None},
    ]

    timeline = client.get(f"/repos/{repo_id}/timeline").json()
    assert timeline["commit_count"] == 3
    assert [n["message"] for n in timeline["nodes"]] == [
        "add extra", "second commit", "initial commit"]

    third = client.post("/repos", json={"repo_url": str(sample_repo),
                                        "max_commits": 10})
    third_status = client.get(f"/repos/{third.json()['job_id']}").json()
    assert third_status["status"] == "ready"
    assert third_status["repo_id"] == repo_id
    assert third_status["commits_parsed"] == 0
    assert client.get(f"/repos/{repo_id}/timeline").json()["commit_count"] == 3


def test_ingest_rejects_bad_url():
    resp = client.post("/repos", json={"repo_url": "ftp://example.com/x.git"})
    assert resp.status_code == 400
    assert "scheme" in resp.json()["detail"]


def test_ingest_rejects_overlong_url():
    resp = client.post("/repos", json={"repo_url": "https://example.com/" + "x" * 2048})
    assert resp.status_code == 422


def test_ingest_rejects_empty_url():
    resp = client.post("/repos", json={"repo_url": "   "})
    assert resp.status_code == 400


def test_job_status_unknown_job_404():
    resp = client.get("/repos/does-not-exist")
    assert resp.status_code == 404


def test_ingest_caps_max_commits(sample_repo: Path, monkeypatch):
    from app.routers import repos as repos_router

    monkeypatch.setattr(repos_router.settings, "max_commits", 1)
    resp = client.post("/repos", json={"repo_url": str(sample_repo), "max_commits": 5000})
    assert resp.status_code == 202
    status = client.get(f"/repos/{resp.json()['job_id']}").json()
    assert status["status"] == "ready"
    assert status["commits_parsed"] == 1

"""API tests for the timeline endpoint: GET /repos/{repo_id}/timeline."""

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture()
def repo_id(tmp_path: Path) -> str:
    repo = tmp_path / "sample"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "app.py").write_text("print('v1')\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    (repo / "app.py").write_text("print('v1')\nprint('v2')\n")
    (repo / "hot.py").write_text("x = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "second commit")

    resp = client.post("/repos", json={"repo_url": str(repo)})
    assert resp.status_code == 202
    status = client.get(f"/repos/{resp.json()['job_id']}").json()
    assert status["status"] == "ready"
    return status["repo_id"]


def test_timeline_returns_nodes_edges_and_churn(repo_id: str):
    tl = client.get(f"/repos/{repo_id}/timeline").json()
    assert tl["repo_id"] == repo_id
    assert tl["commit_count"] == 2
    assert len(tl["nodes"]) == 2

    newest = tl["nodes"][0]
    assert newest["message"] == "second commit"
    assert newest["additions"] == 2  # one line in app.py + hot.py
    assert newest["files_changed"] == 2
    assert len(newest["sha"]) == 40

    # Every non-root commit links to its parent.
    assert len(tl["edges"]) == 1
    assert tl["edges"][0]["target"] == newest["sha"]
    assert tl["edges"][0]["source"] == tl["nodes"][1]["sha"]

    # Churn aggregates per file, hottest first.
    churn = {f["path"]: f for f in tl["file_churn"]}
    assert churn["app.py"]["commits"] == 2
    assert churn["hot.py"]["commits"] == 1


def test_timeline_nodes_carry_file_paths(repo_id: str):
    tl = client.get(f"/repos/{repo_id}/timeline").json()
    by_sha = {n["sha"]: n for n in tl["nodes"]}
    newest = tl["nodes"][0]
    # newest commit touched both files; oldest only app.py
    assert sorted(by_sha[newest["sha"]]["files"]) == ["app.py", "hot.py"]
    assert by_sha[tl["nodes"][1]["sha"]]["files"] == ["app.py"]
    assert tl["file_churn"][0]["path"] == "app.py"


def test_timeline_respects_limit(repo_id: str):
    tl = client.get(f"/repos/{repo_id}/timeline", params={"limit": 1}).json()
    assert len(tl["nodes"]) == 1
    assert tl["commit_count"] == 2  # total is still reported
    assert tl["offset"] == 0
    assert tl["limit"] == 1
    assert tl["has_more"] is True
    assert tl["next_offset"] == 1


def test_timeline_default_page_metadata(repo_id: str):
    # No params: the original single-payload behavior, now labelled.
    tl = client.get(f"/repos/{repo_id}/timeline").json()
    assert tl["offset"] == 0
    assert tl["limit"] == 500
    assert tl["has_more"] is False
    assert tl["next_offset"] is None


def test_timeline_pages_slice_the_history(repo_id: str):
    page1 = client.get(
        f"/repos/{repo_id}/timeline", params={"limit": 1, "offset": 0}
    ).json()
    page2 = client.get(
        f"/repos/{repo_id}/timeline",
        params={"limit": 1, "offset": page1["next_offset"]},
    ).json()

    assert [n["message"] for n in page1["nodes"]] == ["second commit"]
    assert [n["message"] for n in page2["nodes"]] == ["initial commit"]
    assert page2["offset"] == 1
    assert page2["commit_count"] == 2
    assert page2["has_more"] is False
    assert page2["next_offset"] is None

    # The parent edge crossing the page boundary is on page 1, so a
    # client merging pages keeps the full graph.
    assert page1["edges"] == [
        {"source": page2["nodes"][0]["sha"], "target": page1["nodes"][0]["sha"]}
    ]


def test_timeline_offset_beyond_end_is_an_empty_page(repo_id: str):
    tl = client.get(f"/repos/{repo_id}/timeline", params={"offset": 99}).json()
    assert tl["nodes"] == []
    assert tl["commit_count"] == 2
    assert tl["has_more"] is False
    assert tl["next_offset"] is None


@pytest.mark.parametrize(
    "params",
    [
        {"offset": -1},
        {"limit": 0},
        {"limit": 2001},
    ],
)
def test_timeline_rejects_out_of_bounds_page_params(repo_id: str, params: dict):
    resp = client.get(f"/repos/{repo_id}/timeline", params=params)
    assert resp.status_code == 422


def test_timeline_unknown_repo_404():
    resp = client.get("/repos/no-such-repo/timeline")
    assert resp.status_code == 404

"""API tests for semantic code search: GET /repos/{repo_id}/search."""

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args],
                   check=True, capture_output=True)


@pytest.fixture()
def repo_id(tmp_path: Path) -> str:
    repo = tmp_path / "searchable"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "alice@example.com")
    _git(repo, "config", "user.name", "Alice")
    (repo / "auth.py").write_text(
        "def authenticate_user(password):\n"
        "    return verify_hash(password)\n"
        "\n"
        "def verify_hash(password):\n"
        "    return True\n"
    )
    (repo / "charts.py").write_text(
        "def render_chart(canvas):\n    draw_axes(canvas)\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add auth and charts")

    resp = client.post("/repos", json={"repo_url": str(repo)})
    assert resp.status_code == 202
    status = client.get(f"/repos/{resp.json()['job_id']}").json()
    assert status["status"] == "ready"
    return status["repo_id"]


def test_search_returns_ranked_chunks_with_line_refs(repo_id: str):
    resp = client.get(f"/repos/{repo_id}/search",
                      params={"q": "login password check credentials"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["repo_id"] == repo_id
    assert body["query"] == "login password check credentials"
    assert body["hits"]
    top = body["hits"][0]
    assert top["path"] == "auth.py"
    assert top["symbol"] in {"authenticate_user", "verify_hash"}
    # Line references point at the real definition in the fixture.
    expected = {"authenticate_user": (1, 2), "verify_hash": (4, 5)}
    assert (top["start_line"], top["end_line"]) == expected[top["symbol"]]
    scores = [h["score"] for h in body["hits"]]
    assert scores == sorted(scores, reverse=True)


def test_search_limit_bounds_results(repo_id: str):
    body = client.get(f"/repos/{repo_id}/search",
                      params={"q": "password", "limit": 1}).json()
    assert len(body["hits"]) == 1


def test_search_validates_inputs(repo_id: str):
    assert client.get(f"/repos/{repo_id}/search").status_code == 422
    assert client.get(f"/repos/{repo_id}/search",
                      params={"q": "x"}).status_code == 422
    assert client.get(f"/repos/{repo_id}/search",
                      params={"q": "  "}).status_code == 422
    assert client.get(f"/repos/{repo_id}/search",
                      params={"q": "ok", "limit": 0}).status_code == 422
    assert client.get(f"/repos/{repo_id}/search",
                      params={"q": "ok", "limit": 51}).status_code == 422
    assert client.get(f"/repos/{repo_id}/search",
                      params={"q": "y" * 501}).status_code == 422


def test_search_unknown_repo_404():
    resp = client.get("/repos/no-such-repo/search", params={"q": "password"})
    assert resp.status_code == 404

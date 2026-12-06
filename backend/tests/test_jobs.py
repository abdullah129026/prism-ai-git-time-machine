"""Tests for the job store and the background ingest runner."""

import json
from pathlib import Path
from types import SimpleNamespace

from app.services import git_parser, jobs
from app.services.intent import INTENT_CACHE_VERSION, CommitIntent
from app.services.jobs import JobStore, repo_dir, run_ingest, store
from app.services.storage import DiskRepoStorage


def _settings_with_data_dir(tmp_path):
    return SimpleNamespace(data_dir=tmp_path)


def _intent(sha, cache_version=INTENT_CACHE_VERSION):
    return CommitIntent(sha=sha, why="fix a crash", bug_fixed="null deref",
                        risk="none", confidence=0.9,
                        cache_version=cache_version)


def _commit(sha, message):
    return git_parser.ParsedCommit(
        sha=sha, message=message, author="T", author_email="t@e.c",
        committed_at="2026-01-01T00:00:00+00:00")


def test_find_repo_id_by_url_and_append_commits(tmp_path):
    """v2 item 2 slice 1: a stored URL resolves to its repo id, and
    appending new commits prepends them newest-first, dedupes by sha,
    and caps the history."""
    local = JobStore(storage=DiskRepoStorage(tmp_path / "store"))
    local.store_repo("repo-1", "https://example.com/r.git",
                     [_commit("c3", "third"), _commit("c2", "second"),
                      _commit("c1", "first")])
    assert local.find_repo_id_by_url("https://example.com/r.git") == "repo-1"
    assert local.find_repo_id_by_url("https://example.com/other.git") is None

    merged = local.append_commits(
        "repo-1", [_commit("c5", "fifth"), _commit("c4", "fourth"),
                   _commit("c3", "third")], max_commits=4)
    assert [c.sha for c in merged] == ["c5", "c4", "c3", "c2"]
    assert local.get_repo("repo-1")["commits"] == merged
    assert local.append_commits("no-such-repo", [], 10) is None


def test_append_commits_survives_restart(tmp_path):
    """The merged timeline persists: a store rebuilt from the same
    disk storage serves the appended commits."""
    storage = DiskRepoStorage(tmp_path / "store")
    first = JobStore(storage=storage)
    first.store_repo("repo-1", "https://example.com/r.git",
                     [_commit("c1", "first")])
    first.append_commits("repo-1", [_commit("c2", "second")], 10)

    reloaded = JobStore(storage=DiskRepoStorage(tmp_path / "store"))
    repo = reloaded.get_repo("repo-1")
    assert [c.sha for c in repo["commits"]] == ["c2", "c1"]


def test_get_intent_drops_stale_disk_entry_even_when_unlink_fails(
        monkeypatch, tmp_path):
    # A stale on-disk entry whose delete fails must still read as a miss,
    # never raise: the disk cache is best-effort, the caller just re-analyzes.
    stale = tmp_path / "store" / "intents" / "repo-a" / "deadbeef.json"
    stale.parent.mkdir(parents=True)
    stale.write_text(json.dumps(
        _intent("deadbeef", cache_version=0).to_dict()))

    def _boom(self):
        raise OSError("disk is read-only")

    monkeypatch.setattr(Path, "unlink", _boom)
    store = JobStore(storage=DiskRepoStorage(tmp_path / "store"))
    assert store.get_intent("repo-a", "deadbeef") is None
    assert stale.exists()  # the failed delete left the file behind


def test_set_intent_keeps_memory_cache_when_disk_write_fails(
        monkeypatch, tmp_path):
    # Disk is best-effort: a failed write must not lose the in-memory entry
    # the rest of the request is about to read back.
    def _boom(self, data, *args, **kwargs):
        raise OSError("disk is read-only")

    monkeypatch.setattr(Path, "write_text", _boom)
    store = JobStore(storage=DiskRepoStorage(tmp_path / "store"))
    intent = _intent("abc123")
    store.set_intent("repo-disk", "abc123", intent)
    assert store.get_intent("repo-disk", "abc123") is intent


def test_list_intents_scopes_to_repo(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "get_settings",
                        lambda: _settings_with_data_dir(tmp_path))
    store.set_intent("repo-a", "sha1", _intent("sha1"))
    store.set_intent("repo-a", "sha2", _intent("sha2"))
    store.set_intent("repo-b", "sha1", _intent("sha1"))
    assert {i.sha for i in store.list_intents("repo-a")} == {"sha1", "sha2"}
    assert {i.sha for i in store.list_intents("repo-b")} == {"sha1"}


def test_update_unknown_job_is_noop():
    # Updating a job that doesn't exist must not raise.
    store.update("no-such-job", status="ready")
    assert store.get("no-such-job") is None


def test_run_ingest_unknown_job_returns():
    assert run_ingest("no-such-job") is None


def test_run_ingest_records_failure_on_job():
    # gopher:// is rejected by URL validation without any DNS or network —
    # the point under test is the "never raises" contract: the failure is
    # recorded on the job so GET /repos/{job_id} can report it.
    job = store.create("gopher://example.com/repo.git", 10)
    run_ingest(job.job_id)
    updated = store.get(job.job_id)
    assert updated.status == "error"
    assert updated.finished_at is not None
    assert updated.error
    assert "scheme" in updated.error


def test_failed_clone_marks_clone_stage_failed_and_parse_pending():
    """v2 item 3 slice 1: a failed clone records the failure on the
    clone stage and leaves parse pending (never ran), so a later
    retry knows exactly where to resume."""
    job = store.create("gopher://example.com/repo.git", 10)
    run_ingest(job.job_id)
    updated = store.get(job.job_id)
    assert updated.status == "error"
    assert [(s.name, s.status) for s in updated.stages] == [
        ("clone", "failed"), ("parse", "pending")]
    assert updated.stages[0].error
    assert "scheme" in updated.stages[0].error
    assert updated.stages[1].error is None


def test_failed_ingest_removes_partial_clone(monkeypatch):
    # A clone that dies halfway must not leave a partial repo dir behind:
    # failed ingests would otherwise accumulate disk silently.
    def _fail_mid_clone(url, dest, **kwargs):
        dest.mkdir(parents=True)
        (dest / "partial").write_text("half-cloned")
        raise RuntimeError("clone died halfway")

    monkeypatch.setattr(git_parser, "clone_repo", _fail_mid_clone)
    job = store.create("https://example.com/repo.git", 10)
    run_ingest(job.job_id)
    assert store.get(job.job_id).status == "error"
    assert not repo_dir(job.repo_id).exists()

"""Tests for the repo storage layer (PRISM v2 item 1).

The storage interface lets a JobStore survive a backend restart: a
second store built against the same directory still serves the repos
and jobs the first one saved, without a re-ingest.
"""

import json

from app.services.git_parser import FileChange, ParsedCommit
from app.services.intent import CommitIntent
from app.services.jobs import JobStore
from app.services.storage import DiskRepoStorage


def _commit(sha):
    return ParsedCommit(sha=sha, message="fix it", author="Ada",
                        author_email="ada@example.com",
                        committed_at="2026-01-01T00:00:00+00:00",
                        parents=[],
                        files=[FileChange(path="a.py", additions=3,
                                          deletions=1)])


def test_store_survives_recreation_against_same_dir(tmp_path):
    # The item 1 done criterion, at store level: recreate the store
    # against the same directory and the repo is still queryable.
    first = JobStore(storage=DiskRepoStorage(tmp_path))
    job = first.create("https://example.com/repo.git", 10)
    first.store_repo(job.repo_id, "https://example.com/repo.git",
                     [_commit("abc")])
    first.update(job.job_id, status="ready", commits_parsed=1)

    second = JobStore(storage=DiskRepoStorage(tmp_path))
    repo = second.get_repo(job.repo_id)
    assert repo is not None
    assert repo["repo_url"] == "https://example.com/repo.git"
    assert [c.sha for c in repo["commits"]] == ["abc"]
    assert repo["commits"][0].files[0].path == "a.py"
    restored = second.get(job.job_id)
    assert restored is not None
    assert restored.status == "ready"
    assert restored.commits_parsed == 1


def test_job_stages_survive_recreation(tmp_path):
    """v2 item 3 slice 1: a job's stage list persists through the
    disk storage, so a restarted backend still reports which stage a
    job reached."""
    first = JobStore(storage=DiskRepoStorage(tmp_path))
    job = first.create("https://example.com/repo.git", 10)
    first.init_stages(job.job_id, ["clone", "parse"])
    first.set_stage(job.job_id, "clone", "done")
    first.set_stage(job.job_id, "parse", "failed", error="walk died")

    second = JobStore(storage=DiskRepoStorage(tmp_path))
    restored = second.get(job.job_id)
    assert [(s.name, s.status, s.error) for s in restored.stages] == [
        ("clone", "done", None), ("parse", "failed", "walk died")]


def test_legacy_job_without_stages_still_loads(tmp_path):
    """Jobs written before v2 item 3 carry no "stages" key: they load
    with an empty stage list instead of being dropped."""
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    (jobs_dir / "old-job.json").write_text(json.dumps({
        "job_id": "old-job", "repo_url": "https://example.com/r.git",
        "repo_id": "repo-1", "max_commits": 10, "status": "ready",
        "stage_detail": "parsed 1 commits", "commits_parsed": 1,
        "error": None, "created_at": "2026-01-01T00:00:00+00:00",
        "finished_at": "2026-01-01T00:01:00+00:00"}))
    second = JobStore(storage=DiskRepoStorage(tmp_path))
    restored = second.get("old-job")
    assert restored is not None
    assert restored.status == "ready"
    assert restored.stages == []


def test_attach_storage_hydrates_store_from_disk(tmp_path):
    # Lifespan wiring: a store created empty, then attached to the disk
    # root a previous process wrote to, serves that process's repos and
    # jobs without a re-ingest. Entries already in memory win.
    first = JobStore(storage=DiskRepoStorage(tmp_path))
    job = first.create("https://example.com/repo.git", 10)
    first.store_repo(job.repo_id, "https://example.com/repo.git",
                     [_commit("abc")])

    second = JobStore()
    kept = second.create("https://example.com/kept.git", 10)
    second.attach_storage(DiskRepoStorage(tmp_path))
    assert second.get_repo(job.repo_id) is not None
    assert second.get_repo(job.repo_id)["commits"][0].sha == "abc"
    assert second.get(job.job_id) is not None
    assert second.get(kept.job_id) is not None


def test_attach_storage_in_memory_entry_wins(tmp_path):
    first = JobStore(storage=DiskRepoStorage(tmp_path))
    job = first.create("https://example.com/repo.git", 10)
    first.store_repo(job.repo_id, "https://example.com/repo.git",
                     [_commit("abc")])

    second = JobStore()
    second.store_repo(job.repo_id, "https://example.com/other.git",
                      [_commit("zzz")])
    second.attach_storage(DiskRepoStorage(tmp_path))
    repo = second.get_repo(job.repo_id)
    assert repo["repo_url"] == "https://example.com/other.git"
    assert repo["commits"][0].sha == "zzz"


def test_store_without_storage_is_memory_only():
    # No storage given: today's behaviour, a fresh store sees nothing.
    store = JobStore()
    job = store.create("https://example.com/repo.git", 10)
    store.store_repo(job.repo_id, "https://example.com/repo.git",
                     [_commit("abc")])
    assert JobStore().get_repo(job.repo_id) is None


def test_corrupt_stored_file_is_skipped_not_fatal(tmp_path):
    # A corrupt file on disk must not stop the store from starting:
    # it is skipped, the rest loads.
    (tmp_path / "repos").mkdir()
    (tmp_path / "repos" / "bad.json").write_text("{not json")
    store = JobStore(storage=DiskRepoStorage(tmp_path))
    assert store.get_repo("bad") is None


def _intent(sha):
    return CommitIntent(sha=sha, why="w", bug_fixed=None, risk="r",
                        confidence=0.7)


def test_intents_survive_recreation_against_same_dir(tmp_path):
    # Intents go through the same interface: a fresh store on the same
    # root re-serves a cached intent without re-analysis.
    first = JobStore(storage=DiskRepoStorage(tmp_path))
    first.set_intent("repo1", "abc", _intent("abc"))

    second = JobStore(storage=DiskRepoStorage(tmp_path))
    cached = second.get_intent("repo1", "abc")
    assert cached is not None
    assert cached.why == "w"

    third = JobStore(storage=DiskRepoStorage(tmp_path))
    assert [i.sha for i in third.list_intents("repo1")] == ["abc"]


def test_intents_without_storage_are_memory_only():
    # No storage given: a fresh store sees no intent, like repos.
    store = JobStore()
    store.set_intent("repo1", "abc", _intent("abc"))
    assert JobStore().get_intent("repo1", "abc") is None


def test_attach_storage_serves_stored_intents(tmp_path):
    # Lifespan wiring: attach after creation, stored intents are served.
    first = JobStore(storage=DiskRepoStorage(tmp_path))
    first.set_intent("repo1", "abc", _intent("abc"))

    second = JobStore()
    second.attach_storage(DiskRepoStorage(tmp_path))
    assert second.get_intent("repo1", "abc") is not None


def test_stale_stored_intent_is_ignored_and_removed(tmp_path):
    # A stored entry from an older prompt format is a miss, and the
    # stale file is cleaned up, like the old direct-disk cache did.
    stale = _intent("cafe01").to_dict()
    stale["cache_version"] = 0
    path = tmp_path / "intents" / "repo1" / "cafe01.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(stale))
    store = JobStore(storage=DiskRepoStorage(tmp_path))
    assert store.get_intent("repo1", "cafe01") is None
    assert not path.exists()


def test_corrupt_stored_intent_is_a_miss(tmp_path):
    path = tmp_path / "intents" / "repo1" / "bad01.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not valid json")
    store = JobStore(storage=DiskRepoStorage(tmp_path))
    assert store.get_intent("repo1", "bad01") is None

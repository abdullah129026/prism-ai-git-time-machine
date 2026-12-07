"""Background ingest jobs: clone a repo, parse its history, track progress.

Week 1 uses a thread-safe in-memory store — enough for a single API
process. A durable queue (Redis/RQ) replaces this before multi-worker
deploys.
"""

from __future__ import annotations

import shutil
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from app.config import get_settings
from app.services import git_parser
from app.services.git_parser import ParsedCommit
from app.services.intent import INTENT_CACHE_VERSION, CommitIntent

if TYPE_CHECKING:
    from app.services.storage import RepoStorage


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class Stage:
    """One named step of an ingest run (v2 item 3).

    Status is pending | running | done | failed | skipped. The stage
    list records what the job actually ran: a full ingest runs clone
    then parse, an incremental ingest runs fetch (fetch_new_commits
    fetches and parses the new range in one step). Intent warming and
    embedding indexing are not ingest stages: they still run on
    demand from the analyze routes, so they never appear here; the
    model is a plain list, so a later slice can add stages if that
    ever moves into the pipeline.
    """

    name: str
    status: str = "pending"  # pending | running | done | failed | skipped
    error: str | None = None


@dataclass
class Job:
    job_id: str
    repo_url: str
    repo_id: str
    max_commits: int
    status: str = "queued"  # queued | cloning | parsing | ready | error
    stage_detail: str = ""
    commits_parsed: int = 0
    error: str | None = None
    created_at: str = field(default_factory=_now)
    finished_at: str | None = None
    stages: list[Stage] = field(default_factory=list)


class JobStore:
    """Thread-safe registry of ingest jobs and parsed repo snapshots.

    With a storage given (v2 item 1), jobs, repos, and cached intents
    are persisted through it and reloaded on construction, so a backend
    restart no longer loses ingested repos. Without one, the store is
    memory-only, as before.
    """

    def __init__(self, storage: RepoStorage | None = None) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._repos: dict[str, dict] = {}
        self._intents: dict[str, CommitIntent] = {}
        self._storage = storage
        if storage is not None:
            self._repos = storage.load_all_repos()
            self._jobs = storage.load_all_jobs()

    def attach_storage(self, storage: RepoStorage) -> None:
        """Wire durable storage in at startup (main.lifespan).

        The module-level store is created before settings are read, so
        the app attaches storage once the data dir is known. Entries
        already in memory win; storage fills the gaps, so a restart
        re-serves the repos and jobs the previous process saved.
        """
        with self._lock:
            self._storage = storage
            for repo_id, repo in storage.load_all_repos().items():
                self._repos.setdefault(repo_id, repo)
            for job_id, job in storage.load_all_jobs().items():
                self._jobs.setdefault(job_id, job)

    def _save_job_locked(self, job: Job) -> None:
        if self._storage is not None:
            self._storage.save_job(job)

    def _intent_key(self, repo_id: str, sha: str) -> str:
        return f"{repo_id}:{sha}"

    def get_intent(self, repo_id: str, sha: str) -> CommitIntent | None:
        """Return a cached intent, checking memory then storage.

        Entries from an older prompt format are treated as a miss (and
        dropped) so analysis is never served from a stale schema.
        """
        key = self._intent_key(repo_id, sha)
        with self._lock:
            cached = self._intents.get(key)
        if cached is not None:
            if cached.cache_version == INTENT_CACHE_VERSION:
                return cached
            with self._lock:
                self._intents.pop(key, None)
        if self._storage is None:
            return None
        data = self._storage.load_intent(repo_id, sha)
        if data is None:
            return None
        if data.get("cache_version") != INTENT_CACHE_VERSION:
            self._storage.delete_intent(repo_id, sha)
            return None
        try:
            intent = CommitIntent.from_dict(data)
        except KeyError:
            return None
        with self._lock:
            self._intents[key] = intent
        return intent

    def set_intent(self, repo_id: str, sha: str, intent: CommitIntent) -> None:
        """Cache an intent in memory and in storage (survives restarts)."""
        with self._lock:
            self._intents[self._intent_key(repo_id, sha)] = intent
        if self._storage is not None:
            self._storage.save_intent(repo_id, sha, intent.to_dict())

    def list_intents(self, repo_id: str) -> list[CommitIntent]:
        with self._lock:
            found = {k: i for k, i in self._intents.items()
                     if k.startswith(f"{repo_id}:")}
        if self._storage is not None:
            for sha, data in self._storage.load_all_intents(repo_id).items():
                key = self._intent_key(repo_id, sha)
                if key in found:
                    continue  # in-memory entry wins, as in attach_storage
                if data.get("cache_version") != INTENT_CACHE_VERSION:
                    continue
                try:
                    found[key] = CommitIntent.from_dict(data)
                except KeyError:
                    continue
        return list(found.values())

    def create(self, repo_url: str, max_commits: int,
               repo_id: str | None = None) -> Job:
        """Mint a job. A caller that already resolved the URL to a
        stored repo id (v2 item 2 re-ingest) passes it so the job
        extends that repo instead of minting a second one."""
        job = Job(
            job_id=uuid.uuid4().hex,
            repo_url=repo_url,
            repo_id=repo_id or uuid.uuid4().hex[:12],
            max_commits=max_commits,
        )
        with self._lock:
            self._jobs[job.job_id] = job
            self._save_job_locked(job)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def update(self, job_id: str, **fields) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            for key, value in fields.items():
                setattr(job, key, value)
            self._save_job_locked(job)

    def init_stages(self, job_id: str, names: list[str]) -> None:
        """Set the stage list for a run, all pending.

        Called once at the start of a run (full ingest: clone, parse;
        incremental: fetch). Replaces any list from an earlier attempt
        of the same job, so a fallback re-clone after a failed fetch
        starts from a clean stage list.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.stages = [Stage(name=name) for name in names]
            self._save_job_locked(job)

    def set_stage(self, job_id: str, name: str, status: str,
                  error: str | None = None) -> None:
        """Move one named stage to a status, persisting the job.

        A stage not in the list is appended, so a stage added by a
        later slice still records on jobs created before it existed.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            for stage in job.stages:
                if stage.name == name:
                    stage.status = status
                    stage.error = error
                    break
            else:
                job.stages.append(Stage(name=name, status=status,
                                        error=error))
            self._save_job_locked(job)

    def store_repo(self, repo_id: str, repo_url: str, commits: list[ParsedCommit]) -> None:
        with self._lock:
            self._repos[repo_id] = {
                "repo_url": repo_url,
                "commits": commits,
                "parsed_at": _now(),
            }
            if self._storage is not None:
                self._storage.save_repo(repo_id, self._repos[repo_id])

    def get_repo(self, repo_id: str) -> dict | None:
        with self._lock:
            return self._repos.get(repo_id)

    def find_repo_id_by_url(self, repo_url: str) -> str | None:
        """Repo id already stored for this URL, or None.

        The re-ingest path (v2 item 2) reuses it so a second ingest
        of the same URL extends the same repo instead of minting a
        second one. Stored repos are hydrated from storage on
        construction, so this covers persisted repos too.
        """
        with self._lock:
            for repo_id, repo in self._repos.items():
                if repo.get("repo_url") == repo_url:
                    return repo_id
        return None

    def append_commits(self, repo_id: str, new_commits: list[ParsedCommit],
                       max_commits: int) -> list[ParsedCommit] | None:
        """Prepend new commits (newest-first) to a stored repo.

        Dedupes by sha and caps the history at max_commits, so a
        re-ingest keeps one timeline per repo id. Returns the merged
        list, or None when the repo is unknown.
        """
        with self._lock:
            repo = self._repos.get(repo_id)
            if repo is None:
                return None
            seen = {c.sha for c in new_commits}
            merged = list(new_commits)
            for commit in repo["commits"]:
                if commit.sha not in seen:
                    seen.add(commit.sha)
                    merged.append(commit)
            repo["commits"] = merged[:max(1, max_commits)]
            repo["parsed_at"] = _now()
            if self._storage is not None:
                self._storage.save_repo(repo_id, repo)
            return repo["commits"]


store = JobStore()


@contextmanager
def _stage(job_id: str, name: str):
    """Mark a stage running, then done, or failed with the error.

    The failure is recorded on the stage and re-raised: the caller
    still decides what the job as a whole does (retry, fall back, or
    fail), but the stage list always says which step broke and which
    steps never ran. Later slices build the retry on this record.
    """
    store.set_stage(job_id, name, "running")
    try:
        yield
    except Exception as exc:
        store.set_stage(job_id, name, "failed", error=str(exc)[:500])
        raise
    store.set_stage(job_id, name, "done")


def repo_dir(repo_id: str) -> Path:
    return get_settings().data_dir / "repos" / repo_id


def _run_incremental(job_id: str, job: Job, dest: Path,
                     existing: dict, reset_stages: bool = True) -> None:
    """Fetch only the commits after the stored HEAD and merge them in.

    Raises ValueError when the stored HEAD is not an ancestor of the
    new HEAD (rewritten history) or the clone dir is not a git repo:
    the caller falls back to a full re-clone under the same repo id.
    A retry (v2 item 3) passes reset_stages=False so the failed
    fetch stage keeps its record instead of starting from a clean
    stage list.
    """
    settings = get_settings()
    old_head = existing["commits"][0].sha
    store.update(job_id, status="fetching",
                 stage_detail=f"fetching new commits for {job.repo_url}")
    if reset_stages:
        store.init_stages(job_id, ["fetch"])
    with _stage(job_id, "fetch"):
        new_commits, _new_head = git_parser.fetch_new_commits(
            dest, old_head, max_commits=job.max_commits,
            timeout=settings.clone_timeout_seconds)
    if not new_commits:
        store.update(job_id, status="ready",
                     stage_detail="already up to date",
                     commits_parsed=0, finished_at=_now())
        return
    store.append_commits(job.repo_id, new_commits, job.max_commits)
    store.update(job_id, status="ready",
                 stage_detail=f"added {len(new_commits)} new commits",
                 commits_parsed=len(new_commits), finished_at=_now())


def run_ingest(job_id: str) -> None:
    """Background task: clone the repo and walk its history.

    A repeat ingest of a URL whose repo is already stored fetches only
    the commits after the stored HEAD (v2 item 2) instead of cloning
    and parsing the full history again. Never raises — failures are
    recorded on the job so that GET /repos/{job_id} can report them.
    """
    settings = get_settings()
    job = store.get(job_id)
    if job is None:
        return
    dest = repo_dir(job.repo_id)
    # True once this run holds a good clone: the incremental branch
    # starts from one, the full branch gains one after the clone
    # stage. A failure after that point must keep the clone, so a
    # retry can re-run the failed stage alone (v2 item 3); only a
    # failure before or during the clone leaves a partial dir behind
    # to clean up.
    clone_done = False
    try:
        existing = store.get_repo(job.repo_id)
        if (existing is not None and existing.get("commits")
                and dest.is_dir()):
            clone_done = True
            try:
                _run_incremental(job_id, job, dest, existing)
                return
            except ValueError:
                # History was rewritten upstream (or the clone dir is
                # not a git repo): drop the stale clone and re-clone
                # in full under the same repo id instead of merging
                # two histories.
                shutil.rmtree(dest, ignore_errors=True)
                clone_done = False
        store.init_stages(job_id, ["clone", "parse"])
        store.update(job_id, status="cloning",
                     stage_detail=f"cloning {job.repo_url}")
        with _stage(job_id, "clone"):
            git_parser.clone_repo(job.repo_url, dest,
                                  timeout=settings.clone_timeout_seconds,
                                  depth=job.max_commits)
        clone_done = True
        store.update(job_id, status="parsing",
                     stage_detail="walking commit history")
        with _stage(job_id, "parse"):
            commits = git_parser.walk_history(dest,
                                              max_commits=job.max_commits)
        store.store_repo(job.repo_id, job.repo_url, commits)
        store.update(job_id, status="ready",
                     stage_detail=f"parsed {len(commits)} commits",
                     commits_parsed=len(commits), finished_at=_now())
    except Exception as exc:  # noqa: BLE001 — surfaced via job status
        # A failed clone must not leave a partial clone behind: it
        # wastes disk, and nothing distinguishes it from a usable
        # repo later. A failed parse or fetch keeps the good clone
        # (see clone_done): retry_ingest resumes from it. The dir
        # is always data_dir/repos/<uuid>, created by this job.
        if not clone_done:
            shutil.rmtree(dest, ignore_errors=True)
        store.update(job_id, status="error", stage_detail="ingest failed",
                     error=str(exc)[:500], finished_at=_now())


def retry_ingest(job_id: str) -> bool:
    """Retry only the failed stage of a failed ingest (v2 item 3).

    Returns True when a retry ran, False when there is nothing to
    retry (unknown job, job not failed, or no failed stage). A failed
    parse re-runs the walk against the clone the first attempt left
    behind, and a failed fetch re-fetches only the new range: neither
    clones a second time. A failed clone, or a missing clone dir,
    falls back to a full run_ingest. Never raises — failures are
    recorded on the job so GET /repos/{job_id} can report them.
    """
    job = store.get(job_id)
    if job is None or job.status != "error":
        return False
    failed = [s for s in job.stages if s.status == "failed"]
    if not failed:
        return False
    name = failed[0].name
    dest = repo_dir(job.repo_id)
    if name == "parse" and dest.is_dir():
        try:
            store.update(job_id, status="parsing",
                         stage_detail="retrying parse stage", error=None)
            with _stage(job_id, "parse"):
                commits = git_parser.walk_history(
                    dest, max_commits=job.max_commits)
            store.store_repo(job.repo_id, job.repo_url, commits)
            store.update(job_id, status="ready",
                         stage_detail=f"parsed {len(commits)} commits",
                         commits_parsed=len(commits), finished_at=_now())
        except Exception as exc:  # noqa: BLE001 — surfaced via job status
            store.update(job_id, status="error",
                         stage_detail="retry failed",
                         error=str(exc)[:500], finished_at=_now())
        return True
    if name == "fetch" and dest.is_dir():
        existing = store.get_repo(job.repo_id)
        if existing is not None and existing.get("commits"):
            try:
                _run_incremental(job_id, job, dest, existing,
                                 reset_stages=False)
            except ValueError:
                # Rewritten history during the retry: drop the stale
                # clone and re-clone in full under the same repo id.
                shutil.rmtree(dest, ignore_errors=True)
                run_ingest(job_id)
            except Exception as exc:  # noqa: BLE001 — job status
                store.update(job_id, status="error",
                             stage_detail="retry failed",
                             error=str(exc)[:500], finished_at=_now())
            return True
    run_ingest(job_id)
    return True

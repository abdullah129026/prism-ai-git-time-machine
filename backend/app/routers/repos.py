"""Repo ingestion routes: submit a URL, track parsing jobs."""

import json

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.services import git_parser
from app.services.jobs import retry_ingest, run_ingest, store

router = APIRouter()
settings = get_settings()


class IngestRequest(BaseModel):
    # A URL longer than this cannot be a real repo address; rejecting it
    # at validation keeps a huge payload from reaching DNS and git.
    repo_url: str = Field(max_length=2048)
    max_commits: int = Field(default=500, ge=1, le=5000)


class IngestResponse(BaseModel):
    job_id: str
    status: str


class StageResponse(BaseModel):
    name: str
    status: str  # pending | running | done | failed | skipped
    error: str | None = None


class JobStatusResponse(BaseModel):
    job_id: str
    repo_id: str
    status: str
    stage_detail: str
    commits_parsed: int
    error: str | None = None
    stages: list[StageResponse] = []


@router.post("", response_model=IngestResponse, status_code=202)
def ingest_repo(body: IngestRequest, background: BackgroundTasks) -> IngestResponse:
    try:
        repo_url = git_parser.validate_repo_url(body.repo_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # A repeat ingest of a stored URL extends that repo (v2 item 2):
    # the job carries the existing repo id so the timeline stays one
    # repo instead of minting a second one.
    existing_repo_id = store.find_repo_id_by_url(repo_url)
    job = store.create(repo_url, min(body.max_commits, settings.max_commits),
                       repo_id=existing_repo_id)
    background.add_task(run_ingest, job.job_id)
    return IngestResponse(job_id=job.job_id, status=job.status)


class DemoResponse(BaseModel):
    enabled: bool
    repo_id: str | None = None
    status: str  # disabled | seeding | ready


def _demo_repo_id(cfg: Settings) -> str | None:
    marker = cfg.data_dir / "demo.json"
    if not marker.exists():
        return None
    try:
        data = json.loads(marker.read_text())
    except (OSError, ValueError):
        return None
    # A truncated or hand-edited marker may parse to a non-object; the
    # endpoint must degrade to "seeding", never 500 on .get.
    return data.get("repo_id") if isinstance(data, dict) else None


# Registered before /{job_id} so "demo" isn't captured as a job id.
@router.get("/demo", response_model=DemoResponse)
def demo_status() -> DemoResponse:
    cfg = get_settings()
    if not cfg.demo_repo.strip():
        return DemoResponse(enabled=False, status="disabled")
    repo_id = _demo_repo_id(cfg)
    if repo_id is not None and store.get_repo(repo_id) is not None:
        return DemoResponse(enabled=True, repo_id=repo_id, status="ready")
    return DemoResponse(enabled=True, status="seeding")


@router.post("/{job_id}/retry", response_model=IngestResponse,
               status_code=202)
def retry_repo(job_id: str, background: BackgroundTasks) -> IngestResponse:
    """Retry only the failed stage of a failed ingest (v2 item 3).

    A failed parse or fetch resumes against the clone the first
    attempt left behind, with no second clone; a failed clone
    re-runs the full ingest. 409 when the job has no failed stage
    to retry, 404 for an unknown job.
    """
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="unknown job_id")
    if job.status != "error" or not any(
            s.status == "failed" for s in job.stages):
        raise HTTPException(status_code=409,
                            detail="job has no failed stage to retry")
    background.add_task(retry_ingest, job.job_id)
    return IngestResponse(job_id=job.job_id, status=job.status)


@router.get("/{job_id}", response_model=JobStatusResponse)
def job_status(job_id: str) -> JobStatusResponse:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="unknown job_id")
    return JobStatusResponse(
        job_id=job.job_id,
        repo_id=job.repo_id,
        status=job.status,
        stage_detail=job.stage_detail,
        commits_parsed=job.commits_parsed,
        error=job.error,
        stages=[StageResponse(name=s.name, status=s.status, error=s.error)
                for s in job.stages],
    )

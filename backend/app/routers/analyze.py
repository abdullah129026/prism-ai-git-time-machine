"""Analysis routes: timeline, intent, conflict, ownership, code search."""

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel, Field

from app.services import conflict as conflict_service
from app.services import embeddings as embeddings_service
from app.services import git_parser
from app.services import intent as intent_service
from app.services import ownership as ownership_service
from app.services.intent import CommitIntent, IntentUnavailableError
from app.services.jobs import repo_dir, store

router = APIRouter()


class TimelineNode(BaseModel):
    sha: str
    message: str
    author: str
    committed_at: str
    parents: list[str]
    additions: int
    deletions: int
    files_changed: int
    files: list[str] = []  # paths touched — lets views map files back to commits


class TimelineEdge(BaseModel):
    source: str
    target: str


class FileChurn(BaseModel):
    path: str
    additions: int
    deletions: int
    commits: int


class TimelineResponse(BaseModel):
    repo_id: str
    repo_url: str
    commit_count: int  # total commits in the history, across all pages
    offset: int
    limit: int
    has_more: bool
    next_offset: int | None  # pass as `offset` for the next page
    nodes: list[TimelineNode]
    edges: list[TimelineEdge]
    file_churn: list[FileChurn]


@router.get("/{repo_id}/timeline", response_model=TimelineResponse)
def timeline(
    repo_id: str,
    limit: int = Query(default=500, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
) -> TimelineResponse:
    """3D-ready timeline JSON: commit nodes on a time axis, parent edges,
    and per-file churn for the file "buildings" view.

    Paginated newest-first: `offset`/`limit` slice the history, and
    `has_more`/`next_offset` say whether (and where) another page
    follows. Defaults keep the original single-payload behavior.
    `file_churn` covers only the returned page, so a client loading
    page by page sums it across pages."""
    snapshot = store.get_repo(repo_id)
    if snapshot is None:
        raise HTTPException(
            status_code=404, detail="unknown repo_id — ingest a repo first")

    total = len(snapshot["commits"])
    commits = snapshot["commits"][offset:offset + limit]
    # Parents anywhere in the history, not just this page: the edge
    # crossing a page boundary must survive a client merging pages.
    # Renderers already skip edges whose endpoint is not loaded yet.
    known = {c.sha for c in snapshot["commits"]}

    nodes = [
        TimelineNode(
            sha=c.sha,
            message=c.message,
            author=c.author,
            committed_at=c.committed_at,
            parents=c.parents,
            additions=c.additions,
            deletions=c.deletions,
            files_changed=len(c.files),
            files=[f.path for f in c.files],
        )
        for c in commits
    ]
    edges = [
        TimelineEdge(source=parent, target=c.sha)
        for c in commits
        for parent in c.parents
        if parent in known
    ]

    churn: dict[str, FileChurn] = {}
    for c in commits:
        for f in c.files:
            entry = churn.setdefault(
                f.path, FileChurn(path=f.path, additions=0, deletions=0, commits=0))
            entry.additions += f.additions
            entry.deletions += f.deletions
            entry.commits += 1
    top_files = sorted(
        churn.values(), key=lambda e: e.additions + e.deletions, reverse=True)[:50]

    next_offset = offset + len(commits)
    has_more = next_offset < total
    return TimelineResponse(
        repo_id=repo_id,
        repo_url=snapshot["repo_url"],
        commit_count=total,
        offset=offset,
        limit=limit,
        has_more=has_more,
        next_offset=next_offset if has_more else None,
        nodes=nodes,
        edges=edges,
        file_churn=top_files,
    )


class ConflictRequest(BaseModel):
    # Empty refs are a client error (422), not an "unknown ref" (404):
    # the service layer can only report refs it was actually given.
    base: str = Field(min_length=1)
    head: str = Field(min_length=1)


class IntentCommitSummary(BaseModel):
    sha: str
    message: str
    author: str
    committed_at: str
    additions: int
    deletions: int
    files_changed: int


class IntentResponse(BaseModel):
    repo_id: str
    cached: bool
    commit: IntentCommitSummary
    intent: CommitIntent | None
    intent_available: bool = True


def _find_commit(snapshot: dict, sha: str):
    """Find a commit by full or short SHA.

    Raises ValueError when the prefix matches more than one commit —
    like git, refuse to guess which one was meant.
    """
    matches = [commit for commit in snapshot["commits"]
               if commit.sha == sha or commit.sha.startswith(sha)]
    if len(matches) > 1:
        raise ValueError(f"ambiguous commit sha: {sha!r}")
    return matches[0] if matches else None


def _commit_summary(commit) -> IntentCommitSummary:
    return IntentCommitSummary(
        sha=commit.sha,
        message=commit.message,
        author=commit.author,
        committed_at=commit.committed_at,
        additions=commit.additions,
        deletions=commit.deletions,
        files_changed=len(commit.files),
    )


def _generate_and_cache(repo_id: str, sha: str, message: str) -> CommitIntent:
    """Generate intent for one commit, cache it, and return it."""
    diff = git_parser.diff_for_commit(repo_dir(repo_id), sha)
    intent = intent_service.generate_intent(sha, message, diff)
    store.set_intent(repo_id, sha, intent)
    return intent


#: Per-request LLM budget (his call 2026-12-13): one analyze request
#: may trigger at most this many paid generations, however large a
#: limit a caller asks for. Was 200 behind one rate-limit token.
MAX_INTENT_CALLS_PER_REQUEST = 20


class AnalyzeIntentRequest(BaseModel):
    limit: int = Field(default=20, ge=1, le=MAX_INTENT_CALLS_PER_REQUEST)


# Defined before intent/{sha} so "analyze" is never captured as a sha.
@router.post("/{repo_id}/intent/analyze")
def analyze_intent(repo_id: str, body: AnalyzeIntentRequest,
                   background: BackgroundTasks) -> dict:
    """Warm the intent cache for the N most recent commits (background)."""
    snapshot = store.get_repo(repo_id)
    if snapshot is None:
        raise HTTPException(
            status_code=404, detail="unknown repo_id — ingest a repo first")
    if not intent_service.is_configured():
        raise HTTPException(
            status_code=503,
            detail="intent engine unavailable — set PRISM_QWEN_API_KEY, "
                   "PRISM_BEDROCK_API_KEY, PRISM_GEMINI_API_KEY or "
                   "PRISM_GROQ_API_KEY")
    background.add_task(_warm_intent_cache, repo_id, body.limit)
    return {"started": True, "repo_id": repo_id, "limit": body.limit}


def _resolve_commit(repo_id: str, sha: str):
    snapshot = store.get_repo(repo_id)
    if snapshot is None:
        raise HTTPException(
            status_code=404, detail="unknown repo_id — ingest a repo first")
    try:
        commit = _find_commit(snapshot, sha)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if commit is None:
        raise HTTPException(
            status_code=404, detail=f"unknown commit: {sha}")
    return commit


@router.get("/{repo_id}/intent/{sha}", response_model=IntentResponse)
def commit_intent(repo_id: str, sha: str) -> IntentResponse:
    """Why / what bug / what risk for one commit, cache only.

    GET is strictly read-only (his call 2026-12-13): a cache miss
    returns intent=None and never triggers a paid generation, so a
    cross-site <img> embed cannot spend from visitors' browsers.
    Generation is the POST below; intent_available tells the client
    whether POSTing is worth it.
    """
    commit = _resolve_commit(repo_id, sha)
    cached = store.get_intent(repo_id, commit.sha)
    return IntentResponse(
        repo_id=repo_id, cached=cached is not None,
        commit=_commit_summary(commit), intent=cached,
        intent_available=cached is not None
        or intent_service.is_configured())


@router.post("/{repo_id}/intent/{sha}", response_model=IntentResponse)
def generate_commit_intent(repo_id: str, sha: str) -> IntentResponse:
    """Generate (or return cached) intent for one commit.

    The state-changing half of the intent pair: POST only, and the
    cross-site POST guard refuses browser requests whose Origin is
    not an allowed CORS origin.
    """
    commit = _resolve_commit(repo_id, sha)
    cached = store.get_intent(repo_id, commit.sha)
    if cached is not None:
        return IntentResponse(
            repo_id=repo_id, cached=True,
            commit=_commit_summary(commit), intent=cached)
    try:
        intent = _generate_and_cache(repo_id, commit.sha, commit.message)
    except IntentUnavailableError:
        return IntentResponse(
            repo_id=repo_id, cached=False,
            commit=_commit_summary(commit), intent=None,
            intent_available=False)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return IntentResponse(
        repo_id=repo_id, cached=False,
        commit=_commit_summary(commit), intent=intent)




def _warm_intent_cache(repo_id: str, limit: int) -> None:
    """Background task: analyze the N most recent uncached commits.

    Sequential by design (no recursion, no fan-out threads), and the
    per-request budget caps paid calls even if limit is larger.
    """
    snapshot = store.get_repo(repo_id)
    if snapshot is None:
        return
    budget = min(limit, MAX_INTENT_CALLS_PER_REQUEST)
    generated = 0
    for commit in snapshot["commits"][:limit]:
        if generated >= budget:
            break
        if store.get_intent(repo_id, commit.sha) is not None:
            continue
        try:
            _generate_and_cache(repo_id, commit.sha, commit.message)
            generated += 1
        except (IntentUnavailableError, ValueError):
            break  # key missing or repo gone — no point continuing




class ConflictFileOverlap(BaseModel):
    path: str
    symbols: list[str]
    shared_lines: int


class ConflictPredictionResponse(BaseModel):
    base: str
    head: str
    probability: float
    overlapping_symbols: list[str]
    overlapping_files: list[ConflictFileOverlap]
    explanation: str


@router.post("/{repo_id}/predict-conflict",
            response_model=ConflictPredictionResponse)
def predict_conflict(repo_id: str, body: ConflictRequest) -> ConflictPredictionResponse:
    """Merge-conflict probability for `head` into `base`.

    Compares both branches against their merge-base: files changed on
    both sides feed Tree-sitter AST overlap analysis. 404 when the
    repo or either ref is unknown.
    """
    snapshot = store.get_repo(repo_id)
    if snapshot is None:
        raise HTTPException(
            status_code=404, detail="unknown repo_id — ingest a repo first")
    try:
        result = conflict_service.predict_conflict(
            repo_dir(repo_id), body.base, body.head)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ConflictPredictionResponse(
        base=result.base,
        head=result.head,
        probability=result.probability,
        overlapping_symbols=result.overlapping_symbols,
        overlapping_files=[
            ConflictFileOverlap(
                path=f.path, symbols=f.symbols, shared_lines=f.shared_lines)
            for f in result.overlapping_files
        ],
        explanation=result.explanation,
    )


class BranchesResponse(BaseModel):
    branches: list[str]
    default_branch: str | None


@router.get("/{repo_id}/branches", response_model=BranchesResponse)
def list_branches(repo_id: str) -> BranchesResponse:
    """Branch names for the conflict-prediction pickers, default first.

    404 when the repo is unknown, same contract as predict-conflict.
    """
    snapshot = store.get_repo(repo_id)
    if snapshot is None:
        raise HTTPException(
            status_code=404, detail="unknown repo_id — ingest a repo first")
    names, default = conflict_service.list_branches(repo_dir(repo_id))
    return BranchesResponse(branches=names, default_branch=default)


class OwnershipOwner(BaseModel):
    login: str
    score: float
    lines: int
    commits: int
    evidence: list[str]


class OwnershipResponse(BaseModel):
    repo_id: str
    path: str | None
    commit_count: int
    owners: list[OwnershipOwner]
    related_paths: list[str]


def _warm_chunk_index(snapshot, repo_id: str,
                      extra_path: str | None = None) -> None:
    """Keep the chunk index warm: top-churn files, bounded, idempotent.

    Ownership and code search share this so both query the same index
    scope. Indexing is upsert-only with stable point ids, so repeat
    calls are cheap no-ops for unchanged files.
    """
    churn: dict[str, int] = {}
    for commit in snapshot["commits"]:
        for f in commit.files:
            churn[f.path] = churn.get(f.path, 0) + f.additions + f.deletions
    top_files = sorted(churn, key=churn.get, reverse=True)[:20]
    if extra_path and extra_path not in top_files:
        top_files.append(extra_path)
    embeddings_service.index_scope(repo_dir(repo_id), repo_id, top_files)


class SearchHit(BaseModel):
    path: str
    symbol: str
    kind: str
    start_line: int
    end_line: int
    score: float


class SearchResponse(BaseModel):
    repo_id: str
    query: str
    hits: list[SearchHit]


@router.get("/{repo_id}/search", response_model=SearchResponse)
def search_code(
    repo_id: str,
    q: str = Query(min_length=2, max_length=500),
    limit: int = Query(default=10, ge=1, le=50),
) -> SearchResponse:
    """Semantic code search over the indexed chunks (v2 item 8).

    A natural-language or code query returns ranked chunks with file
    path and line references, from the same Qdrant index ownership
    scoring uses. The index covers the top-churn files (warmed here,
    bounded and idempotent), not every file in the repo.
    """
    snapshot = store.get_repo(repo_id)
    if snapshot is None:
        raise HTTPException(
            status_code=404, detail="unknown repo_id — ingest a repo first")
    query = q.strip()
    if len(query) < 2:
        raise HTTPException(
            status_code=422, detail="query must be at least 2 characters")
    _warm_chunk_index(snapshot, repo_id)
    hits = embeddings_service.similar_chunks(repo_id, query, top_k=limit)
    return SearchResponse(
        repo_id=repo_id,
        query=query,
        hits=[
            SearchHit(
                path=h.path, symbol=h.symbol, kind=h.kind,
                start_line=h.start_line, end_line=h.end_line,
                score=h.score)
            for h in hits
        ],
    )


@router.get("/{repo_id}/ownership", response_model=OwnershipResponse)
def ownership(repo_id: str, path: str | None = None) -> OwnershipResponse:
    """Semantic code ownership: who understands this code, not git blame.

    Scores authors by substantive, recent, intent-understood changes
    (cached intent confidence weights each commit). `path` scopes to one
    file or directory; without it the whole repo is ranked. `related_paths`
    lists files with semantically similar code, from the Qdrant chunk index.
    """
    snapshot = store.get_repo(repo_id)
    if snapshot is None:
        raise HTTPException(
            status_code=404, detail="unknown repo_id — ingest a repo first")
    try:
        owners = ownership_service.semantic_owners(repo_id, path)
    except ValueError as exc:
        detail = str(exc)
        status_code = 400 if detail.startswith("invalid path") else 404
        raise HTTPException(status_code=status_code, detail=detail) from exc

    _warm_chunk_index(snapshot, repo_id, extra_path=path)

    related_paths: list[str] = []
    if path:
        # Same symlink guard as the index: a path inside the repo that
        # resolves outside it must not be read, even though `..` and
        # absolute paths are already rejected upstream.
        root = repo_dir(repo_id)
        target = root / path
        try:
            resolved = target.resolve()
            inside = resolved.is_relative_to(root.resolve())
            # Bound the read to the chunk index's per-file cap: the
            # whole file used to be embedded here, so one 26 MB file
            # cost ~4 s of CPU and ~300 MB of RSS in embed_text.
            # The prefix is enough for a similarity query, and the
            # replace keeps a cut multi-byte char at the boundary
            # from failing the decode.
            if inside and target.is_file():
                with target.open("rb") as f:
                    raw = f.read(embeddings_service.MAX_FILE_BYTES)
                text = raw.decode("utf-8", errors="replace")
            else:
                text = ""
        except OSError:
            text = ""
        if text:
            hits = embeddings_service.similar_chunks(
                repo_id, text, top_k=5, exclude_path=path)
            for hit in hits:
                if hit.path not in related_paths:
                    related_paths.append(hit.path)

    return OwnershipResponse(
        repo_id=repo_id,
        path=path,
        commit_count=sum(o.commits for o in owners),
        owners=[
            OwnershipOwner(
                login=o.login, score=o.score, lines=o.lines,
                commits=o.commits, evidence=o.evidence)
            for o in owners
        ],
        related_paths=related_paths,
    )

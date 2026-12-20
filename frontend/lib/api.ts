/** Typed client for the PRISM backend API. */

const API_BASE =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") ??
  "http://localhost:8000";

// Optional: route API traffic through the API Contract Firewall proxy. When
// set, every request carries the service key the proxy uses to pick the
// origin. Unset by default so local dev against the backend keeps working.
const ACF_API_KEY = process.env.NEXT_PUBLIC_ACF_API_KEY;

export interface CommitSummary {
  sha: string;
  message: string;
  author: string;
  committed_at: string;
  additions: number;
  deletions: number;
  files_changed: number;
}

export interface CommitIntent {
  sha: string;
  why: string;
  bug_fixed: string | null;
  risk: string;
  confidence: number;
  model: string;
  generated_at: string;
}

export interface IntentResponse {
  repo_id: string;
  cached: boolean;
  commit: CommitSummary;
  intent: CommitIntent | null;
  intent_available: boolean;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

/** Bound on one attempt: the backend runs on a free tier that cold-starts,
 *  so give it a full minute, but never hang a single attempt forever on a
 *  dead connection. */
const REQUEST_TIMEOUT_MS = 60_000;

/* ------------------------------------------------------------------ */
/* Wake-and-retry: the backend sleeps after ~15 idle minutes on the    */
/* free tier. A cold hit fails with a network error ("Failed to        */
/* fetch") or a gateway status while Render boots it, which reads      */
/* like a broken app. Instead, treat unreachable as "server waking":   */
/* flag it so the UI can show a calm notice, retry every few seconds   */
/* for about 3 minutes, and only then surface a plain error.           */
/* ------------------------------------------------------------------ */

const WAKE_RETRY_INTERVAL_MS = 5_000;
const WAKE_WINDOW_MS = 180_000;

const SERVER_UNREACHABLE_MESSAGE =
  "Could not reach the server. It may still be starting up. Give it a moment and try again.";

let wakeCount = 0;
const wakeListeners = new Set<(waking: boolean) => void>();

function emitWake() {
  const waking = wakeCount > 0;
  wakeListeners.forEach((listener) => listener(waking));
}

function beginWake() {
  wakeCount += 1;
  if (wakeCount === 1) emitWake();
}

function endWake() {
  wakeCount = Math.max(0, wakeCount - 1);
  if (wakeCount === 0) emitWake();
}

/** Subscribe to "server is waking" changes; returns an unsubscribe fn. */
export function subscribeServerWaking(
  listener: (waking: boolean) => void,
): () => void {
  wakeListeners.add(listener);
  return () => {
    wakeListeners.delete(listener);
  };
}

export function isServerWaking(): boolean {
  return wakeCount > 0;
}

const sleep = (ms: number) =>
  new Promise((resolve) => setTimeout(resolve, ms));

/** Fetch failures that mean "no live server answered", not a real error:
 *  a TypeError is the browser's network failure ("Failed to fetch"), and
 *  TimeoutError is our own per-attempt bound expiring on a hung socket. */
function isWakeFailure(err: unknown): boolean {
  if (err instanceof TypeError) return true;
  return err instanceof Error && err.name === "TimeoutError";
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (ACF_API_KEY) headers.set("x-api-key", ACF_API_KEY);
  const deadline = Date.now() + WAKE_WINDOW_MS;
  let waking = false;
  try {
    for (;;) {
      let res: Response | null = null;
      let failure: unknown = null;
      try {
        res = await fetch(`${API_BASE}${path}`, {
          ...init,
          headers,
          signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        });
      } catch (err) {
        failure = err;
      }
      if (failure !== null && !isWakeFailure(failure)) throw failure;
      const gatewayDown =
        res !== null &&
        (res.status === 502 || res.status === 503 || res.status === 504);
      if (failure === null && res !== null && !gatewayDown) {
        // A live server answered: success, or a real HTTP error.
        if (!res.ok) {
          let detail = `request failed (${res.status})`;
          try {
            const body = await res.json();
            if (typeof body?.detail === "string") detail = body.detail;
          } catch {
            /* keep default */
          }
          throw new ApiError(res.status, detail);
        }
        return (await res.json()) as T;
      }
      // Unreachable, timed out, or a gateway error: probably waking up.
      if (Date.now() + WAKE_RETRY_INTERVAL_MS >= deadline) {
        throw new ApiError(0, SERVER_UNREACHABLE_MESSAGE);
      }
      if (!waking) {
        waking = true;
        beginWake();
      }
      await sleep(WAKE_RETRY_INTERVAL_MS);
    }
  } finally {
    if (waking) endWake();
  }
}

/** Why / what bug / what risk for one commit. Cached server-side.
 * GET is read-only on the backend; on a cache miss generation is a
 * POST, so a cross-site embed can never trigger paid analysis. */
export async function fetchCommitIntent(
  repoId: string,
  sha: string,
): Promise<IntentResponse> {
  const path =
    `/repos/${encodeURIComponent(repoId)}/intent/${encodeURIComponent(sha)}`;
  const cached = await request<IntentResponse>(path);
  if (cached.intent || !cached.intent_available) return cached;
  return request<IntentResponse>(path, { method: "POST" });
}

/** Warm the intent cache for the N most recent commits (background). */
export function warmIntentCache(
  repoId: string,
  limit = 20,
): Promise<{ started: boolean; repo_id: string; limit: number }> {
  return request(`/repos/${encodeURIComponent(repoId)}/intent/analyze`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ limit }),
  });
}

/* ------------------------------------------------------------------ */
/* Repo ingest (Week 1, Days 3–5): submit a URL, poll the background   */
/* job until the repo is parsed.                                       */
/* ------------------------------------------------------------------ */

export interface IngestJobResponse {
  job_id: string;
  status: string;
}

export interface JobStatus {
  job_id: string;
  repo_id: string;
  /** queued | cloning | fetching | parsing | ready | error — matches backend jobs.py */
  status: string;
  stage_detail: string;
  commits_parsed: number;
  error: string | null;
}

/** Submit a repo URL for background ingestion. Resolves with the job id. */
export function ingestRepo(repoUrl: string): Promise<IngestJobResponse> {
  return request<IngestJobResponse>("/repos", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ repo_url: repoUrl }),
  });
}

/** Poll the status of an ingest job. */
export function fetchJobStatus(jobId: string): Promise<JobStatus> {
  return request<JobStatus>(`/repos/${encodeURIComponent(jobId)}`);
}

export interface DemoStatus {
  enabled: boolean;
  repo_id: string | null;
  /** disabled | seeding | ready */
  status: string;
}

/** Pre-loaded demo repo: whether one is configured and its repo id once ready. */
export function fetchDemoStatus(): Promise<DemoStatus> {
  return request<DemoStatus>("/repos/demo");
}

/* ------------------------------------------------------------------ */
/* Timeline (Week 2, Days 8–10): 3D-ready commit graph + file churn.   */
/* ------------------------------------------------------------------ */

export interface TimelineNode {
  sha: string;
  message: string;
  author: string;
  committed_at: string;
  parents: string[];
  additions: number;
  deletions: number;
  files_changed: number;
  files: string[];
}

export interface TimelineEdge {
  source: string;
  target: string;
}

export interface FileChurn {
  path: string;
  additions: number;
  deletions: number;
  commits: number;
}

export interface TimelineResponse {
  repo_id: string;
  repo_url: string;
  /** Total commits in the history, across all pages. */
  commit_count: number;
  offset: number;
  limit: number;
  has_more: boolean;
  /** Pass as `offset` for the next page; null on the last page. */
  next_offset: number | null;
  nodes: TimelineNode[];
  edges: TimelineEdge[];
  file_churn: FileChurn[];
}

/** 3D-ready timeline JSON: commit nodes on a time axis, parent edges,
 *  and per-file churn for the file "buildings" view.
 *
 *  The endpoint paginates newest-first, so follow `next_offset` until
 *  `has_more` is false and merge the pages: nodes and edges concat
 *  (deduped, in case pages ever overlap), and `file_churn` — which the
 *  backend scopes to each page — is summed per path across pages, then
 *  re-ranked to the same top 50 a single page returns. Small histories
 *  are one page and come back exactly as before. `limit` is the page
 *  size, not a cap on the history. */
export async function fetchTimeline(
  repoId: string,
  limit = 500,
): Promise<TimelineResponse> {
  const nodes: TimelineNode[] = [];
  const seenShas = new Set<string>();
  const edges: TimelineEdge[] = [];
  const seenEdges = new Set<string>();
  const churn = new Map<string, FileChurn>();
  let first: TimelineResponse | null = null;
  let offset = 0;

  for (;;) {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    const page = await request<TimelineResponse>(
      `/repos/${encodeURIComponent(repoId)}/timeline?${params}`,
    );
    first ??= page;
    for (const node of page.nodes) {
      if (seenShas.has(node.sha)) continue;
      seenShas.add(node.sha);
      nodes.push(node);
    }
    for (const edge of page.edges) {
      const key = `${edge.source} ${edge.target}`;
      if (seenEdges.has(key)) continue;
      seenEdges.add(key);
      edges.push(edge);
    }
    for (const file of page.file_churn) {
      const total = churn.get(file.path);
      if (total) {
        total.additions += file.additions;
        total.deletions += file.deletions;
        total.commits += file.commits;
      } else {
        churn.set(file.path, { ...file });
      }
    }
    // Stop on the last page; also stop if a malformed page claims more
    // but does not advance, rather than looping on it forever.
    if (!page.has_more || page.next_offset === null || page.next_offset <= offset) {
      break;
    }
    offset = page.next_offset;
  }

  return {
    repo_id: first.repo_id,
    repo_url: first.repo_url,
    commit_count: first.commit_count,
    offset: 0,
    limit: nodes.length,
    has_more: false,
    next_offset: null,
    nodes,
    edges,
    file_churn: Array.from(churn.values())
      .sort((a, b) => b.additions + b.deletions - (a.additions + a.deletions))
      .slice(0, 50),
  };
}

/* ------------------------------------------------------------------ */
/* Conflict prediction (Week 2, Days 11–12): AST overlap between two   */
/* branches, scored against their merge-base.                          */
/* ------------------------------------------------------------------ */

export interface ConflictFileOverlap {
  path: string;
  symbols: string[];
  shared_lines: number;
}

export interface ConflictPrediction {
  base: string;
  head: string;
  probability: number;
  overlapping_symbols: string[];
  overlapping_files: ConflictFileOverlap[];
  explanation: string;
}

/* ------------------------------------------------------------------ */
/* Semantic ownership (Week 2, Days 13–14): who understands this code, */
/* intent-weighted instead of git blame.                               */
/* ------------------------------------------------------------------ */

export interface OwnershipOwner {
  login: string;
  score: number;
  lines: number;
  commits: number;
  evidence: string[];
}

export interface OwnershipResponse {
  repo_id: string;
  path: string | null;
  commit_count: number;
  owners: OwnershipOwner[];
  related_paths: string[];
}

/** Ranked authors for a path (or the whole repo), plus files holding
 *  semantically similar code. */
export function fetchOwnership(
  repoId: string,
  path?: string,
): Promise<OwnershipResponse> {
  const params = new URLSearchParams();
  if (path?.trim()) params.set("path", path.trim());
  const query = params.toString() ? `?${params}` : "";
  return request<OwnershipResponse>(
    `/repos/${encodeURIComponent(repoId)}/ownership${query}`,
  );
}

/** Probability that merging `head` into `base` hits a conflict. */
export function predictConflict(
  repoId: string,
  base: string,
  head: string,
): Promise<ConflictPrediction> {
  return request<ConflictPrediction>(
    `/repos/${encodeURIComponent(repoId)}/predict-conflict`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base, head }),
    },
  );
}

/* ------------------------------------------------------------------ */
/* Semantic code search (v2 item 8): ranked chunks with line refs,     */
/* from the same chunk index ownership scoring uses.                   */
/* ------------------------------------------------------------------ */

export interface SearchHit {
  path: string;
  /** Qualified symbol name, or "file" for whole-file chunks. */
  symbol: string;
  /** function | method | class | interface | file */
  kind: string;
  start_line: number;
  end_line: number;
  /** Similarity score, higher is closer. */
  score: number;
}

export interface SearchResponse {
  repo_id: string;
  query: string;
  hits: SearchHit[];
}

/** Semantic search over the indexed chunks of the current repo. The
 *  index covers the top-churn files, not every file in the repo. */
export function searchCode(
  repoId: string,
  query: string,
  limit = 10,
): Promise<SearchResponse> {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  return request<SearchResponse>(
    `/repos/${encodeURIComponent(repoId)}/search?${params}`,
  );
}

export interface RepoBranches {
  branches: string[];
  default_branch: string | null;
}

/** Branch names for the conflict-prediction pickers, default first. */
export function getBranches(repoId: string): Promise<RepoBranches> {
  return request<RepoBranches>(
    `/repos/${encodeURIComponent(repoId)}/branches`,
  );
}

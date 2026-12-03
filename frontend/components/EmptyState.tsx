"use client";

import { useEffect } from "react";
import { FolderGit2, Play, RotateCcw } from "lucide-react";
import { usePrismStore } from "@/lib/store";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

/** Actionable empty state: explore a repo URL, or prefill the sample repo. */
export default function EmptyState() {
  const repoUrl = usePrismStore((s) => s.repoUrl);
  const setRepoUrl = usePrismStore((s) => s.setRepoUrl);
  const exploreRepo = usePrismStore((s) => s.exploreRepo);
  const ingestStatus = usePrismStore((s) => s.ingestStatus);
  const ingestError = usePrismStore((s) => s.ingestError);
  const ingestProgress = usePrismStore((s) => s.ingestProgress);
  const demoAvailable = usePrismStore((s) => s.demoAvailable);
  const checkDemo = usePrismStore((s) => s.checkDemo);
  const loadDemo = usePrismStore((s) => s.loadDemo);

  useEffect(() => {
    void checkDemo();
  }, [checkDemo]);

  const ingesting = ingestStatus === "ingesting";

  const loadSample = () =>
    setRepoUrl("https://github.com/abdullah129026/prism-ai-git-time-machine");

  const submit = () => {
    void exploreRepo(repoUrl);
  };

  return (
    <div className="flex h-full animate-[fade-up_300ms_ease-out] flex-col items-center justify-center gap-4 p-8 text-center">
      <FolderGit2 size={28} className="text-ink-faint" />
      <div>
        <h1 className="text-lg font-medium">Explore a repository&rsquo;s history</h1>
        <p className="mt-1 max-w-sm text-sm text-ink-dim">
          Paste a git URL. PRISM clones it, parses every commit, and renders
          the history as a 3D timeline — select any commit to inspect its
          intent.
        </p>
      </div>
      <div className="flex w-full max-w-md gap-2">
        <Input
          className="font-mono"
          placeholder="https://github.com/org/repo"
          spellCheck={false}
          value={repoUrl}
          onChange={(e) => setRepoUrl(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") submit();
          }}
          aria-label="Repository URL"
        />
        <Button
          variant="secondary"
          className="shrink-0"
          onClick={loadSample}
          disabled={ingesting}
        >
          Try sample
        </Button>
        {demoAvailable && (
          <Button
            variant="secondary"
            className="shrink-0"
            onClick={() => void loadDemo()}
            disabled={ingesting}
          >
            <Play size={14} />
            Live demo
          </Button>
        )}
      </div>
      <Button
        onClick={submit}
        loading={ingesting}
        disabled={!repoUrl.trim()}
      >
        {ingesting ? "Cloning and parsing…" : "Explore repository"}
      </Button>
      {ingesting && (
        <p role="status" className="font-mono text-xs text-ink-dim">
          {ingestProgress
            ? `${ingestProgress.stage} — ${ingestProgress.commits} commits parsed`
            : "Starting…"}
        </p>
      )}
      {ingestStatus === "error" && ingestError && (
        <div role="alert" className="flex max-w-md flex-col items-center gap-2">
          <p className="text-xs text-danger">{ingestError}</p>
          <Button
            variant="secondary"
            size="sm"
            onClick={submit}
            disabled={!repoUrl.trim()}
          >
            <RotateCcw size={14} />
            Retry
          </Button>
        </div>
      )}
      <p className="font-mono text-xs text-ink-faint">
        3D timeline: click a node, scrub the axis, or use ↑ ↓
      </p>
    </div>
  );
}

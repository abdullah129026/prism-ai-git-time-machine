"use client";

import { GitBranch, Search } from "lucide-react";
import { usePrismStore } from "@/lib/store";
import CommandPalette from "@/components/CommandPalette";
import ThemeToggle from "@/components/ThemeToggle";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

/** Top bar: wordmark, repo URL input + Explore, command palette trigger. */
export default function TopBar() {
  const repoUrl = usePrismStore((s) => s.repoUrl);
  const setRepoUrl = usePrismStore((s) => s.setRepoUrl);
  const exploreRepo = usePrismStore((s) => s.exploreRepo);
  const ingestStatus = usePrismStore((s) => s.ingestStatus);
  const ingestError = usePrismStore((s) => s.ingestError);

  const ingesting = ingestStatus === "ingesting";

  const submit = () => {
    void exploreRepo(repoUrl);
  };

  return (
    <header className="flex h-12 shrink-0 items-center gap-3 border-b hairline bg-surface px-3">
      <div className="flex items-center gap-2">
        <GitBranch size={16} className="text-accent" />
        <span className="font-mono text-sm font-semibold tracking-wide">PRISM</span>
      </div>

      <form
        className="relative flex max-w-2xl flex-1 items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div className="relative flex-1">
          <Search
            size={14}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-faint"
          />
          <Input
            className="pl-8 font-mono"
            placeholder="Paste a git repo URL to explore…"
            spellCheck={false}
            value={repoUrl}
            onChange={(e) => setRepoUrl(e.target.value)}
            aria-label="Repository URL"
          />
        </div>
        <Button
          type="submit"
          size="sm"
          className="shrink-0"
          loading={ingesting}
          disabled={!repoUrl.trim()}
        >
          {ingesting ? "Parsing…" : "Explore"}
        </Button>
      </form>

      {ingestStatus === "error" && ingestError && (
        <p className="max-w-xs truncate text-xs text-danger" title={ingestError}>
          {ingestError}
        </p>
      )}

      <div className="ml-auto flex items-center gap-2">
        <ThemeToggle />
        <CommandPalette />
      </div>
    </header>
  );
}

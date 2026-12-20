"use client";

import { useEffect, useRef, useState } from "react";
import { Search, X } from "lucide-react";

import { ApiError, searchCode, type SearchResponse } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";

type Status = "idle" | "loading" | "ready" | "error";

/**
 * Semantic code search panel (v2 item 8), opened from the command
 * palette. One query in, ranked chunks out: path, line references,
 * symbol and kind, similarity score. The backend index covers the
 * top-churn files, and the panel says so rather than implying the
 * whole repo was searched.
 */
export default function CodeSearch({
  repoId,
  onClose,
}: {
  repoId: string | null;
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<Status>("idle");
  const [result, setResult] = useState<SearchResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const inputRef = useRef<HTMLInputElement>(null);
  // Latest request wins: a slow earlier search must not overwrite a
  // newer one's results (or land after the panel closed).
  const requestRef = useRef(0);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  // Capture-phase Escape, same as the palette: close the panel without
  // deselecting the commit behind it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onClose]);

  const run = () => {
    const q = query.trim();
    if (!repoId || q.length < 2 || status === "loading") return;
    const request = ++requestRef.current;
    setStatus("loading");
    setError(null);
    searchCode(repoId, q)
      .then((res) => {
        if (requestRef.current !== request) return;
        setResult(res);
        setStatus("ready");
      })
      .catch((err: unknown) => {
        if (requestRef.current !== request) return;
        setError(
          err instanceof ApiError
            ? err.message
            : "Could not reach the PRISM backend.",
        );
        setStatus("error");
      });
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/60 p-4 pt-[12vh]"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="Semantic code search"
      data-code-search
    >
      <div
        className="w-full max-w-2xl animate-[fade-in_150ms_ease-out] overflow-hidden rounded-lg border border-line-2 bg-surface/95 shadow-xl backdrop-blur-md"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b hairline px-4 py-3">
          <div>
            <h2 className="text-sm font-medium text-ink">
              Semantic code search
            </h2>
            <p className="mt-0.5 text-xs text-ink-faint">
              Describe the code in plain words. Searches the indexed
              top-churn files of the current repo.
            </p>
          </div>
          <Button
            variant="ghost"
            size="sm"
            onClick={onClose}
            aria-label="Close code search"
          >
            <X size={14} />
          </Button>
        </div>

        {repoId === null ? (
          <p className="px-4 py-6 text-center text-sm text-ink-faint">
            Explore a repository first, then search its code here.
          </p>
        ) : (
          <>
            <form
              className="flex items-center gap-2 px-4 py-3"
              onSubmit={(e) => {
                e.preventDefault();
                run();
              }}
            >
              <div className="relative flex-1">
                <Search
                  size={14}
                  className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-faint"
                />
                <Input
                  ref={inputRef}
                  className="pl-8"
                  placeholder="e.g. where are passwords verified?"
                  spellCheck={false}
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  aria-label="Semantic code search query"
                />
              </div>
              <Button
                type="submit"
                size="sm"
                className="shrink-0"
                loading={status === "loading"}
                disabled={query.trim().length < 2}
              >
                {status === "loading" ? "Searching…" : "Search"}
              </Button>
            </form>

            <div className="max-h-[50vh] overflow-y-auto px-4 pb-4">
              {status === "idle" && (
                <p className="py-2 text-center text-sm text-ink-faint">
                  Results rank the closest chunks first, with the file and
                  lines to open.
                </p>
              )}

              {status === "loading" && (
                <div
                  className="space-y-2"
                  role="status"
                  aria-label="Searching code"
                >
                  <Skeleton className="h-12" />
                  <Skeleton className="h-12" />
                  <Skeleton className="h-12" />
                </div>
              )}

              {status === "error" && error && (
                <p role="alert" className="py-2 text-sm text-danger">
                  {error}
                </p>
              )}

              {status === "ready" && result && result.hits.length === 0 && (
                <p className="py-2 text-center text-sm text-ink-faint">
                  No matches in the indexed files for{" "}
                  <span className="text-ink-dim">“{result.query}”</span>. Try
                  different words, or a symbol name.
                </p>
              )}

              {status === "ready" && result && result.hits.length > 0 && (
                <>
                  <p className="text-xs text-ink-faint">
                    {result.hits.length}{" "}
                    {result.hits.length === 1 ? "match" : "matches"} for{" "}
                    <span className="text-ink-dim">“{result.query}”</span>,
                    closest first
                  </p>
                  <ul className="mt-2 divide-y divide-line">
                    {result.hits.map((hit) => (
                      <li
                        key={`${hit.path}:${hit.symbol}:${hit.start_line}`}
                        className="flex items-start justify-between gap-3 py-2.5"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="truncate font-mono text-sm font-medium text-ink">
                              {/* Whole-file chunks carry symbol "file";
                                  the filename reads better than repeating
                                  the kind badge. */}
                              {hit.symbol && hit.symbol !== "file"
                                ? hit.symbol
                                : hit.path.split("/").pop()}
                            </span>
                            {hit.kind && (
                              <Badge variant="secondary" className="shrink-0">
                                {hit.kind}
                              </Badge>
                            )}
                          </div>
                          <p
                            className="mt-0.5 truncate font-mono text-xs text-accent"
                            title={hit.path}
                          >
                            {hit.path}
                            <span className="text-ink-faint">
                              {" "}
                              · L{hit.start_line}–L{hit.end_line}
                            </span>
                          </p>
                        </div>
                        <span
                          className="shrink-0 font-mono text-xs text-ink-dim"
                          title="Similarity score"
                        >
                          {hit.score.toFixed(3)}
                        </span>
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

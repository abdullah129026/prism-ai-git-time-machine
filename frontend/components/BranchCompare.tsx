"use client";

import { useEffect, useState } from "react";
import { GitCompareArrows } from "lucide-react";

import { ApiError, getBranches, predictConflict, type ConflictPrediction } from "@/lib/api";
import { usePrismStore } from "@/lib/store";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

type Status = "idle" | "loading" | "ready" | "error";

function riskTone(probability: number): {
  label: string;
  text: string;
  bar: string;
} {
  if (probability >= 0.7)
    return { label: "High", text: "text-danger", bar: "bg-danger" };
  if (probability >= 0.3)
    return { label: "Medium", text: "text-warn", bar: "bg-warn" };
  return { label: "Low", text: "text-ok", bar: "bg-ok" };
}

/** Branch compare: pick two branches, get merge-conflict probability
 *  from AST overlap analysis. Lives at the bottom of the inspector. */
export default function BranchCompare() {
  const repoId = usePrismStore((s) => s.repoId);

  const [base, setBase] = useState("main");
  const [head, setHead] = useState("");
  const [status, setStatus] = useState<Status>("idle");
  const [result, setResult] = useState<ConflictPrediction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [branches, setBranches] = useState<string[] | null>(null);

  useEffect(() => {
    if (!repoId) return;
    let live = true;
    getBranches(repoId)
      .then((res) => {
        if (!live || res.branches.length === 0) return;
        setBranches(res.branches);
        const def =
          res.default_branch && res.branches.includes(res.default_branch)
            ? res.default_branch
            : res.branches[0];
        setBase(def);
        setHead(res.branches.find((b) => b !== def) ?? "");
      })
      .catch(() => {
        // Branch list unavailable: keep the free-text inputs below.
      });
    return () => {
      live = false;
    };
  }, [repoId]);

  if (!repoId) return null;

  const run = () => {
    const b = base.trim();
    const h = head.trim();
    if (!b || !h) {
      setError("Enter both branch names.");
      setStatus("error");
      return;
    }
    setStatus("loading");
    setError(null);
    predictConflict(repoId, b, h)
      .then((res) => {
        setResult(res);
        setStatus("ready");
      })
      .catch((err: unknown) => {
        setError(
          err instanceof ApiError
            ? err.message
            : "Could not reach the PRISM backend.",
        );
        setStatus("error");
      });
  };

  return (
    <div className="border-t hairline p-4">
      <h3 className="text-xs font-medium uppercase tracking-wide text-ink-dim">
        Conflict prediction
      </h3>
      <p className="mt-1 text-xs text-ink-faint">
        Which symbols both branches edit, and how likely the merge fights.
      </p>

      <div className="mt-3 grid grid-cols-2 gap-2">
        <label className="block">
          <span className="text-xs text-ink-faint">Base</span>
          {branches ? (
            <select
              className="mt-1 flex h-9 w-full rounded-md border border-line bg-surface px-3 font-mono text-xs text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
              value={base}
              onChange={(e) => setBase(e.target.value)}
              aria-label="Base branch"
            >
              {branches.map((b) => (
                <option key={b} value={b}>
                  {b}
                </option>
              ))}
            </select>
          ) : (
            <Input
              className="mt-1 font-mono text-xs"
              value={base}
              onChange={(e) => setBase(e.target.value)}
              spellCheck={false}
              aria-label="Base branch"
            />
          )}
        </label>
        <label className="block">
          <span className="text-xs text-ink-faint">Head</span>
          {branches ? (
            <select
              className="mt-1 flex h-9 w-full rounded-md border border-line bg-surface px-3 font-mono text-xs text-ink focus:border-accent focus:outline-none focus:ring-1 focus:ring-accent"
              value={head}
              onChange={(e) => setHead(e.target.value)}
              aria-label="Head branch"
            >
              {branches.map((b) => (
                <option key={b} value={b}>
                  {b}
                </option>
              ))}
            </select>
          ) : (
            <Input
              className="mt-1 font-mono text-xs"
              value={head}
              onChange={(e) => setHead(e.target.value)}
              placeholder="feature/\u2026"
              spellCheck={false}
              aria-label="Head branch"
            />
          )}
        </label>
      </div>

      <Button
        variant="secondary"
        size="sm"
        onClick={run}
        loading={status === "loading"}
        className="mt-3"
      >
        {status !== "loading" && <GitCompareArrows size={14} />}
        {status === "loading" ? "Analyzing…" : "Predict conflict"}
      </Button>

      {status === "error" && error && (
        <p role="alert" className="mt-3 text-xs text-danger">{error}</p>
      )}

      {status === "ready" && result && (
        <CompareResult result={result} />
      )}
    </div>
  );
}

function CompareResult({ result }: { result: ConflictPrediction }) {
  const pct = Math.round(result.probability * 100);
  const tone = riskTone(result.probability);

  return (
    <div className="mt-4">
      <div className="flex items-center justify-between">
        <span className="font-mono text-xs text-ink-dim">
          {result.base} ← {result.head}
        </span>
        <span className={`text-xs font-medium ${tone.text}`}>
          {tone.label} · {pct}%
        </span>
      </div>
      <div className="mt-1.5 h-1 overflow-hidden rounded bg-elevated">
        <div
          className={`h-full rounded transition-all duration-300 ${tone.bar}`}
          style={{ width: `${pct}%` }}
        />
      </div>

      <p className="mt-3 text-sm leading-relaxed text-ink-dim">
        {result.explanation}
      </p>

      {result.overlapping_files.length > 0 && (
        <ul className="mt-3 space-y-2">
          {result.overlapping_files.map((f) => (
            <li key={f.path} className="rounded border hairline bg-elevated p-2.5">
              <p className="font-mono text-xs text-ink">{f.path}</p>
              {f.symbols.length > 0 && (
                <div className="mt-1.5 flex flex-wrap gap-1">
                  {f.symbols.map((s) => (
                    <span
                      key={s}
                      className="rounded border hairline bg-surface px-1.5 py-0.5 font-mono text-xs text-accent"
                    >
                      {s}
                    </span>
                  ))}
                </div>
              )}
              {f.shared_lines > 0 && f.symbols.length === 0 && (
                <p className="mt-1 text-xs text-ink-faint">
                  {f.shared_lines} shared changed{" "}
                  {f.shared_lines === 1 ? "line" : "lines"}
                </p>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

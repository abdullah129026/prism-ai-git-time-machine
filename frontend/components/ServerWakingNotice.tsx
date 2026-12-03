"use client";

import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";

import { isServerWaking, subscribeServerWaking } from "@/lib/api";

/**
 * Calm global notice while the free-tier backend wakes from sleep.
 * The API client flags the waking state and retries on its own, so this
 * is purely informational: no error styling, nothing for the user to do.
 */
export default function ServerWakingNotice() {
  const [waking, setWaking] = useState(isServerWaking);

  useEffect(() => subscribeServerWaking(setWaking), []);

  if (!waking) return null;

  return (
    <div
      role="status"
      className="fixed bottom-4 left-1/2 z-50 flex w-[calc(100%-2rem)] max-w-md -translate-x-1/2 items-start gap-3 rounded-md border border-line-2 bg-surface px-4 py-3 shadow-lg"
    >
      <Loader2
        size={18}
        className="mt-0.5 shrink-0 animate-spin text-accent"
        aria-hidden
      />
      <div>
        <p className="text-sm font-medium text-ink">The server is waking up</p>
        <p className="mt-0.5 text-sm leading-relaxed text-ink-dim">
          Free tier servers sleep when idle, so this can take a minute or
          two. Hang tight, no need to refresh.
        </p>
      </div>
    </div>
  );
}

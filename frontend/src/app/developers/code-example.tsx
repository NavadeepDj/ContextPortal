"use client";

import { useState } from "react";
import { Check, Copy } from "lucide-react";

export function CodeExample({ label, code }: { label: string; code: string }) {
  const [status, setStatus] = useState<"idle" | "copied" | "error">("idle");

  async function copyCode() {
    try {
      await navigator.clipboard.writeText(code);
      setStatus("copied");
    } catch {
      setStatus("error");
    }
  }

  return (
    <div className="mt-4 overflow-hidden rounded-xl border border-zinc-800 bg-zinc-950">
      <div className="flex min-h-11 items-center justify-between gap-3 border-b border-zinc-800 bg-zinc-900/70 px-4">
        <span className="text-xs font-medium text-zinc-400">{label}</span>
        <button
          type="button"
          onClick={copyCode}
          aria-label={`Copy ${label.toLowerCase()}`}
          className="inline-flex shrink-0 items-center gap-1.5 rounded-md px-2 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800 hover:text-white focus-visible:outline-2 focus-visible:outline-blue-400"
        >
          {status === "copied" ? (
            <Check className="size-3.5 text-emerald-400" aria-hidden="true" />
          ) : (
            <Copy className="size-3.5" aria-hidden="true" />
          )}
          {status === "copied" ? "Copied" : "Copy"}
        </button>
        <span className="sr-only" role="status">
          {status === "copied" && `${label} copied to clipboard.`}
          {status === "error" && "Could not copy. Select the code to copy it manually."}
        </span>
      </div>
      <pre
        tabIndex={0}
        aria-label={label}
        className="overflow-x-auto px-4 py-3.5 text-[13px] leading-6 text-zinc-200 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-blue-400"
      >
        <code>{code}</code>
      </pre>
      {status === "error" && (
        <p className="border-t border-zinc-800 px-4 py-2 text-xs text-amber-300">
          Copy unavailable. Select the code to copy it manually.
        </p>
      )}
    </div>
  );
}

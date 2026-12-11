"use client";

import React, { useEffect, useId, useState } from "react";
import { AlertTriangle } from "lucide-react";

interface MermaidRendererProps {
  source: string;
}

let mermaidReady: Promise<typeof import("mermaid").default> | null = null;

function loadMermaid() {
  // Load mermaid once, in the browser only (it touches the DOM on import).
  if (!mermaidReady) {
    mermaidReady = import("mermaid").then(({ default: mermaid }) => {
      mermaid.initialize({
        startOnLoad: false,
        theme: "dark",
        securityLevel: "strict",
        fontFamily: "inherit",
      });
      return mermaid;
    });
  }
  return mermaidReady;
}

export default function MermaidRenderer({ source }: MermaidRendererProps) {
  const renderId = `mermaid-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const [svg, setSvg] = useState<string>("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setError(null);

    loadMermaid()
      .then((mermaid) => mermaid.render(renderId, source))
      .then(({ svg: rendered }) => {
        if (!cancelled) setSvg(rendered);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setSvg("");
        setError(err instanceof Error ? err.message : String(err));
      });

    return () => {
      cancelled = true;
    };
  }, [renderId, source]);

  if (error) {
    // The backend validates diagrams first, so this should be rare;
    // fall back to the source so nothing is lost.
    return (
      <div className="flex flex-col gap-3">
        <div className="flex items-center gap-2 text-xs text-[var(--accent-danger)]">
          <AlertTriangle size={14} />
          <span>Could not render this diagram: {error}</span>
        </div>
        <pre className="text-xs text-[var(--text-secondary)] font-mono whitespace-pre-wrap overflow-auto">
          {source}
        </pre>
      </div>
    );
  }

  if (!svg) {
    return (
      <div className="flex items-center justify-center h-48 text-sm text-[var(--text-muted)]">
        Rendering diagram…
      </div>
    );
  }

  return (
    <div
      className="mermaid-diagram flex justify-center overflow-auto [&_svg]:max-w-full [&_svg]:h-auto"
      // mermaid.render output with securityLevel "strict" (labels are sanitized)
      dangerouslySetInnerHTML={{ __html: svg }}
    />
  );
}

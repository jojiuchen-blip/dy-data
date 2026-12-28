import type { ReactNode } from "react";

export interface MetricStripProps {
  ariaLabel?: string;
  children: ReactNode;
  className?: string;
  columns?: 3 | 4 | 5 | 6;
  compact?: boolean;
}

export function MetricStrip({
  ariaLabel,
  children,
  className,
  columns = 4,
  compact = false,
}: MetricStripProps) {
  return (
    <section
      aria-label={ariaLabel}
      className={[
        "metric-grid",
        "ui-metric-strip",
        `ui-metric-strip--cols-${columns}`,
        compact ? "ui-metric-strip--compact" : "",
        className,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      {children}
    </section>
  );
}

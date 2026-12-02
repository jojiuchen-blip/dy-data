import type { ReactNode } from "react";

interface FilterFieldProps {
  label: string;
  children: ReactNode;
}

export function FilterField({ label, children }: FilterFieldProps) {
  return (
    <label className="filter-field">
      <span>{label}</span>
      {children}
    </label>
  );
}

interface FilterBarProps {
  actions?: ReactNode;
  ariaLabel?: string;
  children: ReactNode;
  className?: string;
  hint?: ReactNode;
  id?: string;
}

export function FilterBar({
  actions,
  ariaLabel,
  children,
  className,
  hint,
  id,
}: FilterBarProps) {
  return (
    <div
      aria-label={ariaLabel}
      className={[
        "filter-bar",
        actions || hint ? "ui-filter-bar--structured" : "",
        className,
      ]
        .filter(Boolean)
        .join(" ")}
      id={id}
    >
      {children}
      {actions ? <div className="ui-filter-bar__actions">{actions}</div> : null}
      {hint ? <div className="ui-filter-bar__hint">{hint}</div> : null}
    </div>
  );
}

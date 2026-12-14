import React, { useEffect, useRef, useState } from "react";
import { Check, ChevronDown } from "lucide-react";

export interface PopoverOption<T extends string = string> {
  value: T;
  label: string;
  sub?: string;
  icon?: React.ReactNode;
}

interface Props<T extends string> {
  value: T;
  options: PopoverOption<T>[];
  onChange: (val: T) => void;
  direction?: "down" | "up";
  align?: "left" | "right";
  bordered?: boolean;
  prefixIcon?: React.ReactNode;
  title?: string;
}

export function PopoverMenu<T extends string>({
  value,
  options,
  onChange,
  direction = "down",
  align = "left",
  bordered = false,
  prefixIcon,
  title,
}: Props<T>) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const current = options.find((o) => o.value === value) || options[0];

  useEffect(() => {
    if (!open) return;
    const onDocDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDocDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="popover-wrap" ref={wrapRef}>
      <button
        type="button"
        className={`popover-trigger ${bordered ? "bordered" : ""} ${open ? "open" : ""}`}
        onClick={() => setOpen((o) => !o)}
        title={title}
      >
        {prefixIcon || current?.icon}
        <span style={{ maxWidth: 145, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {current?.label || value}
        </span>
        <ChevronDown size={12} className="popover-chevron" style={{ opacity: 0.65 }} />
      </button>

      {open && (
        <div className={`popover-menu ${direction} ${align === "right" ? "right" : ""}`}>
          {options.map((opt) => {
            const active = opt.value === value;
            return (
              <button
                key={opt.value}
                type="button"
                className={`popover-item ${active ? "active" : ""}`}
                onClick={() => {
                  onChange(opt.value);
                  setOpen(false);
                }}
              >
                {opt.icon && <span style={{ display: "inline-flex", flexShrink: 0 }}>{opt.icon}</span>}
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontWeight: active ? 600 : 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {opt.label}
                  </div>
                  {opt.sub && <div className="popover-item-sub">{opt.sub}</div>}
                </div>
                {active && <Check size={13} color="var(--accent)" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

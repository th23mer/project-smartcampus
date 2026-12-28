/** Compteur cliquable : un chiffre, son libellé et, si `onClick` est donné, un filtre à activer. */
import type { LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";

const TONES = {
  neutral: "bg-muted text-foreground",
  sky: "bg-sky-500/10 text-sky-700 dark:text-sky-300",
  violet: "bg-violet-500/10 text-violet-700 dark:text-violet-300",
  emerald: "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  amber: "bg-amber-500/10 text-amber-700 dark:text-amber-300",
} as const;

export type StatTone = keyof typeof TONES;

export function StatTile({
  icon: Icon,
  label,
  value,
  tone = "neutral",
  active = false,
  onClick,
}: {
  icon: LucideIcon;
  label: string;
  /** `null` : pas encore chargé. */
  value: string | number | null;
  tone?: StatTone;
  active?: boolean;
  onClick?: () => void;
}) {
  const content = (
    <>
      <span className={cn("flex size-9 shrink-0 items-center justify-center rounded-lg", TONES[tone])}>
        <Icon className="size-4" aria-hidden />
      </span>
      <span className="min-w-0">
        <span className="block text-xl font-semibold tabular-nums">{value ?? "…"}</span>
        <span className="block text-xs text-muted-foreground">{label}</span>
      </span>
    </>
  );
  const base = "flex items-center gap-3 rounded-xl border bg-card p-4 text-start shadow-sm";
  if (!onClick) return <div className={base}>{content}</div>;
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        base,
        "transition-all outline-none hover:-translate-y-0.5 hover:shadow-md focus-visible:ring-[3px] focus-visible:ring-ring/50 motion-reduce:transform-none",
        active && "border-foreground/40 ring-1 ring-foreground/20",
      )}
    >
      {content}
    </button>
  );
}

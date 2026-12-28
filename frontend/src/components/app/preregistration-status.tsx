/** État d'un dossier : pastille et frise des étapes, communes au candidat et au staff. */
import { Check } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { STATUS_LABELS, type PreregistrationStatus } from "@/lib/api/preregistrations";
import { currentStage, STAGES, statusTone, type StatusTone } from "@/lib/preregistrations/progress";
import { cn } from "@/lib/utils";

const TONES: Record<StatusTone, string> = {
  neutral: "",
  sky: "border-sky-600/40 bg-sky-600/10 text-sky-800 dark:text-sky-300",
  amber: "border-amber-500/50 bg-amber-500/10 text-amber-800 dark:text-amber-300",
  emerald: "border-emerald-600/40 bg-emerald-600/10 text-emerald-800 dark:text-emerald-300",
  muted: "bg-muted text-muted-foreground",
};

export function StatusBadge({ status }: { status: PreregistrationStatus }) {
  return (
    <Badge variant="outline" className={TONES[statusTone(status)]}>
      {STATUS_LABELS[status]}
    </Badge>
  );
}

/** Frise des étapes ; rien pour un dossier clos (refusé, retiré, abandonné). */
export function StageProgress({ status }: { status: PreregistrationStatus }) {
  const current = currentStage(status);
  if (current === null) return null;
  return (
    <ol className="flex" aria-label="Avancement du dossier">
      {STAGES.map((stage, i) => {
        const done = i < current;
        const active = i === current;
        return (
          <li key={stage} aria-current={active ? "step" : undefined} className="relative flex-1 text-center">
            {i > 0 && (
              <span
                aria-hidden
                className={cn("absolute end-1/2 top-3 h-0.5 w-full", i <= current ? "bg-emerald-600" : "bg-border")}
              />
            )}
            <span
              aria-hidden
              className={cn(
                "relative z-10 mx-auto flex size-6 items-center justify-center rounded-full border-2 bg-card text-xs font-medium",
                done && "border-emerald-600 bg-emerald-600 text-white",
                active && "border-foreground",
                !done && !active && "text-muted-foreground",
              )}
            >
              {done ? <Check className="size-3.5" /> : i + 1}
            </span>
            <span className={cn("mt-1 block text-xs", active ? "font-medium" : "text-muted-foreground")}>
              {stage}
              {done && <span className="sr-only"> (fait)</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

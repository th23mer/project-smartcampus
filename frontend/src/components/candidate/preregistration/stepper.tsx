/** Étapes du formulaire : on revient librement en arrière, jamais en avant sans valider. */
import { Check } from "lucide-react";
import { cn } from "@/lib/utils";

export function Stepper({
  steps,
  current,
  canOpen,
  onOpen,
}: {
  steps: readonly string[];
  current: number;
  canOpen: (index: number) => boolean;
  onOpen: (index: number) => void;
}) {
  return (
    <nav aria-label="Étapes de la pré-inscription" className="space-y-3">
      <ol className="flex gap-1 sm:gap-2">
        {steps.map((step, i) => (
          <li key={step} className="flex-1">
            <button
              type="button"
              disabled={!canOpen(i)}
              aria-current={i === current ? "step" : undefined}
              onClick={() => onOpen(i)}
              className="flex w-full flex-col items-center gap-1.5 rounded-md p-1 text-xs outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50 enabled:hover:bg-accent sm:flex-row sm:text-sm"
            >
              <span
                className={cn(
                  "flex size-7 shrink-0 items-center justify-center rounded-full border text-xs font-medium transition-colors",
                  i < current && "border-sky-600 bg-sky-600/10 text-sky-700 dark:text-sky-300",
                  i === current && "border-sky-600 bg-sky-600 text-white",
                )}
              >
                {i < current ? <Check className="size-3.5" aria-hidden /> : i + 1}
              </span>
              <span className={i === current ? "font-medium" : "text-muted-foreground"}>{step}</span>
            </button>
          </li>
        ))}
      </ol>
      <div className="h-1 overflow-hidden rounded-full bg-muted" aria-hidden>
        <div
          className="h-full rounded-full bg-sky-600 transition-[width] duration-500 motion-reduce:transition-none"
          style={{ width: `${((current + 1) / steps.length) * 100}%` }}
        />
      </div>
    </nav>
  );
}

/** Une question avec son corrigé : choix (bonne réponse en vert) ou éléments attendus. */
import { Check, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import type { QcmQuestion } from "@/lib/api/qcm-bank";
import { DIFFICULTY_LABELS, TYPE_LABELS } from "@/lib/qcm/bank";
import { cn } from "@/lib/utils";

function DifficultyDots({ level }: { level: number }) {
  return (
    <span className="inline-flex items-center gap-1" title={DIFFICULTY_LABELS[level - 1]}>
      {[1, 2, 3, 4, 5].map((n) => (
        <span key={n} className={cn("size-1.5 rounded-full", n <= level ? "bg-violet-600" : "bg-muted-foreground/25")} aria-hidden />
      ))}
      <span className="sr-only">Difficulté : {DIFFICULTY_LABELS[level - 1]}</span>
    </span>
  );
}

export function QuestionMeta({ question, criterionLabel }: { question: QcmQuestion; criterionLabel: string }) {
  return (
    <span className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      <DifficultyDots level={question.difficulty} />
      <span>{question.topic}</span>
      <span aria-hidden>·</span>
      <span>{criterionLabel}</span>
      <span aria-hidden>·</span>
      <span>{TYPE_LABELS[question.question_type]}</span>
      {question.origin === "ai_generated" && (
        <Badge variant="outline" className="border-amber-400 text-amber-700 dark:text-amber-300">
          <Sparkles aria-hidden /> Proposée par l&apos;IA
        </Badge>
      )}
    </span>
  );
}

export function QuestionAnswer({ question }: { question: QcmQuestion }) {
  return (
    <div className="space-y-3 text-sm">
      {question.question_type === "choice" ? (
        <ul className="grid gap-2 sm:grid-cols-2">
          {question.options.map((o) => {
            const correct = question.correct_keys.includes(o.key);
            return (
              <li
                key={o.key}
                className={cn("flex items-start gap-2 rounded-md border px-3 py-2", correct && "border-emerald-500 bg-emerald-500/10")}
              >
                <span className="font-medium">{o.key}.</span>
                <span className="min-w-0 flex-1">{o.text}</span>
                {correct && <Check className="mt-0.5 size-4 shrink-0 text-emerald-600" aria-label="Bonne réponse" />}
              </li>
            );
          })}
        </ul>
      ) : (
        <div>
          <p className="font-medium">Éléments attendus</p>
          <ul className="mt-1 list-disc space-y-1 ps-5">
            {question.expected_points.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      )}
      {question.explanation && <p className="text-muted-foreground">Explication : {question.explanation}</p>}
    </div>
  );
}

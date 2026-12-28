"use client";

/**
 * Relecture des brouillons, un par un. Aucune validation groupée : chaque question est une
 * décision humaine, prise après avoir vu l'énoncé et le corrigé.
 */
import { useState } from "react";
import { ArrowRight, Check, PartyPopper, Pencil, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import type { QcmQuestion } from "@/lib/api/qcm-bank";
import { QuestionAnswer, QuestionMeta } from "./question-view";

export function ReviewMode({
  drafts,
  criterionLabel,
  busy,
  onValidate,
  onRetire,
  onEdit,
  onExit,
}: {
  drafts: QcmQuestion[];
  criterionLabel: (key: string | null) => string;
  busy: boolean;
  onValidate: (q: QcmQuestion) => void;
  onRetire: (q: QcmQuestion) => void;
  onEdit: (q: QcmQuestion) => void;
  onExit: () => void;
}) {
  const [total] = useState(drafts.length);
  /** Questions passées : elles restent à relire, à la fin de la file. */
  const [skipped, setSkipped] = useState<string[]>([]);
  const queue = [...drafts].sort((a, b) => skipped.indexOf(a.id) - skipped.indexOf(b.id));
  const current = queue[0];
  const done = Math.max(0, total - drafts.length);
  const percent = total === 0 ? 100 : Math.round((done / total) * 100);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-4">
        <div className="min-w-40 flex-1">
          <div
            role="progressbar"
            aria-label="Questions relues"
            aria-valuemin={0}
            aria-valuemax={total}
            aria-valuenow={done}
            className="h-2 overflow-hidden rounded-full bg-muted"
          >
            <div
              className="h-full rounded-full bg-violet-600 transition-[width] duration-500 motion-reduce:transition-none"
              style={{ width: `${percent}%` }}
            />
          </div>
          <p className="mt-1 text-xs text-muted-foreground">
            {done} relue{done > 1 ? "s" : ""} sur {total}
          </p>
        </div>
        <Button size="sm" variant="ghost" onClick={onExit}>
          Revenir à la liste
        </Button>
      </div>
      {current ? (
        <Card key={current.id} className="animate-in fade-in slide-in-from-right-4 motion-reduce:animate-none">
          <CardContent className="space-y-5">
            <QuestionMeta question={current} criterionLabel={criterionLabel(current.criterion_key)} />
            <p className="text-lg font-medium whitespace-pre-line">{current.stem}</p>
            <QuestionAnswer question={current} />
            <div className="flex flex-wrap gap-2 border-t pt-4">
              <Button disabled={busy} className="bg-emerald-700 text-white hover:bg-emerald-800" onClick={() => onValidate(current)}>
                <Check /> Valider
              </Button>
              <Button disabled={busy} variant="outline" onClick={() => onEdit(current)}>
                <Pencil /> Corriger
              </Button>
              <Button disabled={busy} variant="outline" onClick={() => onRetire(current)}>
                <X /> Refuser
              </Button>
              {queue.length > 1 && (
                <Button
                  disabled={busy}
                  variant="ghost"
                  className="ms-auto"
                  onClick={() => setSkipped((s) => [...s.filter((id) => id !== current.id), current.id])}
                >
                  Passer <ArrowRight />
                </Button>
              )}
            </div>
          </CardContent>
        </Card>
      ) : (
        <Card>
          <CardContent className="flex flex-col items-center gap-3 py-8 text-center">
            <PartyPopper className="size-8 text-violet-600" aria-hidden />
            <p className="font-medium">Toutes les questions sont relues.</p>
            <Button variant="outline" onClick={onExit}>
              Voir la liste
            </Button>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

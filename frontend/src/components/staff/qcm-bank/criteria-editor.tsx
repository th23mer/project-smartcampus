"use client";

/** Critères de notation d'une formation : la barre montre le poids de chacun, le total doit faire 100 %. */
import { useState } from "react";
import { Loader2, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import type { Criterion } from "@/lib/api/qcm-bank";
import { criteriaProblem, criterionKey, totalWeight } from "@/lib/qcm/bank";
import { cn } from "@/lib/utils";

const COLORS = [
  "bg-violet-600",
  "bg-sky-500",
  "bg-emerald-500",
  "bg-amber-500",
  "bg-rose-500",
  "bg-violet-400",
  "bg-sky-700",
  "bg-emerald-700",
  "bg-amber-700",
  "bg-rose-700",
];

/** `isNew` : la clé suit le nom tant que le critère n'est pas enregistré. */
type Row = Criterion & { id: number; isNew: boolean };

export function CriteriaEditor({
  initial,
  suggestions,
  canEdit,
  busy,
  onSave,
}: {
  initial: Criterion[];
  /** Critères déjà utilisés par des questions, mais pas encore définis. */
  suggestions: string[];
  canEdit: boolean;
  busy: boolean;
  onSave: (items: Criterion[]) => void;
}) {
  const [rows, setRows] = useState<Row[]>(() => initial.map((c, id) => ({ ...c, id, isNew: false })));
  const [nextId, setNextId] = useState(initial.length);
  const items = rows.map(({ key, label_fr, description_fr, weight_percent }) => ({
    key,
    label_fr: label_fr.trim(),
    description_fr,
    weight_percent,
  }));
  const problem = criteriaProblem(items);
  const total = totalWeight(items);
  const changed =
    items.length !== initial.length ||
    items.some((c, i) => c.key !== initial[i].key || c.label_fr !== initial[i].label_fr || c.weight_percent !== initial[i].weight_percent);
  const left = suggestions.filter((key) => !rows.some((r) => r.key === key));

  const patch = (id: number, next: Partial<Row>) => setRows((all) => all.map((r) => (r.id === id ? { ...r, ...next } : r)));

  function add(key?: string) {
    const label_fr = key ? key.charAt(0).toUpperCase() + key.slice(1).replaceAll("_", " ") : "";
    setRows((all) => [
      ...all,
      { id: nextId, key: key ?? "", label_fr, description_fr: null, weight_percent: Math.max(1, 100 - totalWeight(all)), isNew: !key },
    ]);
    setNextId((n) => n + 1);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Critères de notation</CardTitle>
        <CardDescription>
          Ils pèsent dans la note du test. Une question ne peut être validée que si son critère est défini ici.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div>
          <div className="flex h-3 overflow-hidden rounded-full bg-muted" aria-hidden>
            {rows.map((r, i) => (
              <span
                key={r.id}
                className={cn("transition-[width] duration-300 motion-reduce:transition-none", COLORS[i % COLORS.length])}
                style={{ width: `${(r.weight_percent / Math.max(100, total)) * 100}%` }}
              />
            ))}
          </div>
          <p
            className={cn(
              "mt-1 text-end text-sm font-medium tabular-nums",
              total === 100 ? "text-emerald-700 dark:text-emerald-400" : "text-amber-700 dark:text-amber-400",
            )}
          >
            Total : {total} %
          </p>
        </div>
        {rows.length === 0 && (
          <p className="text-sm text-muted-foreground">Aucun critère défini : aucun test ne peut être créé pour cette formation.</p>
        )}
        <ul className="space-y-3">
          {rows.map((r, i) => {
            const name = r.label_fr || `critère ${i + 1}`;
            return (
              <li key={r.id} className="grid items-center gap-2 rounded-lg border p-3 sm:grid-cols-[auto_minmax(0,1fr)_minmax(0,1fr)_5.5rem_auto]">
                <span className={cn("hidden size-3 rounded-full sm:block", COLORS[i % COLORS.length])} aria-hidden />
                <Input
                  aria-label={`Nom du critère ${i + 1}`}
                  placeholder="Nom, ex. Bases scolaires"
                  maxLength={100}
                  disabled={!canEdit}
                  value={r.label_fr}
                  onChange={(e) => patch(r.id, { label_fr: e.target.value, ...(r.isNew ? { key: criterionKey(e.target.value) } : {}) })}
                />
                <input
                  type="range"
                  min={1}
                  max={100}
                  className="w-full accent-violet-600"
                  aria-label={`Poids de ${name}`}
                  disabled={!canEdit}
                  value={r.weight_percent}
                  onChange={(e) => patch(r.id, { weight_percent: Number(e.target.value) })}
                />
                <span className="flex items-center gap-1 text-sm">
                  <Input
                    type="number"
                    min={1}
                    max={100}
                    className="px-2 text-end tabular-nums"
                    aria-label={`Poids en pourcentage de ${name}`}
                    disabled={!canEdit}
                    value={r.weight_percent || ""}
                    onChange={(e) => patch(r.id, { weight_percent: Math.min(100, Math.max(0, Math.trunc(Number(e.target.value)))) })}
                  />
                  %
                </span>
                {canEdit && (
                  <Button size="icon-sm" variant="ghost" aria-label={`Retirer ${name}`} onClick={() => setRows((all) => all.filter((x) => x.id !== r.id))}>
                    <Trash2 />
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
        {canEdit && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="outline" disabled={rows.length >= 10} onClick={() => add()}>
                <Plus /> Ajouter un critère
              </Button>
              {left.map((key) => (
                <Button key={key} size="sm" variant="secondary" disabled={rows.length >= 10} onClick={() => add(key)}>
                  <Plus /> {key}
                </Button>
              ))}
            </div>
            {left.length > 0 && (
              <p className="text-xs text-muted-foreground">
                En gris : critères déjà utilisés par les questions, à ajouter pour pouvoir les valider et les poser.
              </p>
            )}
            <div className="flex flex-wrap items-center gap-3">
              <Button disabled={busy || !changed || problem !== null} onClick={() => onSave(items)}>
                {busy && <Loader2 className="animate-spin" />} Enregistrer les critères
              </Button>
              {changed && problem && <p className="text-sm text-amber-700 dark:text-amber-400">{problem}</p>}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

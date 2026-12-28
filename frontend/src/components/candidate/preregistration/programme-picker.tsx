"use client";

/** Choix de la formation parmi celles que l'établissement a publiées. */
import { useEffect, useState } from "react";
import { CheckCircle2, Clock, GraduationCap, Search } from "lucide-react";
import { Loading } from "@/components/app/loading";
import { Notice } from "@/components/app/notice";
import { Segmented } from "@/components/app/segmented";
import { Input } from "@/components/ui/input";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import { LEVEL_LABELS, listProgrammes, type ProgrammeSummary } from "@/lib/api/programmes";
import { matches } from "@/lib/preregistrations/search";
import { cn } from "@/lib/utils";

export function ProgrammePicker({
  selected,
  onSelect,
}: {
  selected: string | null;
  onSelect: (programme: ProgrammeSummary) => void;
}) {
  const [programmes, setProgrammes] = useState<ProgrammeSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [level, setLevel] = useState("all");
  const [search, setSearch] = useState("");

  useEffect(() => {
    listProgrammes()
      .then(setProgrammes)
      .catch((err) => setError(userMessage(apiErrorFromException(err))));
  }, []);

  if (error) return <Notice notice={{ tone: "error", text: error }} />;
  if (!programmes) return <Loading />;
  const levels = Object.keys(LEVEL_LABELS).filter((l) => programmes.some((p) => p.level === l));
  const shown = programmes.filter(
    (p) => (level === "all" || p.level === level) && matches(`${p.name} ${p.institution}`, search),
  );
  return (
    <div className="space-y-4">
      <div className="relative">
        <Search className="pointer-events-none absolute start-3 top-2.5 size-4 text-muted-foreground" aria-hidden />
        <Input
          type="search"
          aria-label="Chercher une formation"
          placeholder="Chercher une formation"
          className="ps-9"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      <Segmented
        label="Niveau"
        value={level}
        onChange={setLevel}
        options={[
          { value: "all", label: "Toutes", count: programmes.length },
          ...levels.map((l) => ({
            value: l,
            label: LEVEL_LABELS[l],
            count: programmes.filter((p) => p.level === l).length,
          })),
        ]}
      />
      {shown.length === 0 && (
        <p className="py-6 text-center text-sm text-muted-foreground">Aucune formation ne correspond.</p>
      )}
      <ul className="grid gap-3 sm:grid-cols-2">
        {shown.map((p) => {
          const active = p.id === selected;
          return (
            <li key={p.id}>
              <button
                type="button"
                aria-pressed={active}
                onClick={() => onSelect(p)}
                className={cn(
                  "group flex h-full w-full flex-col gap-3 rounded-xl border bg-card p-4 text-start shadow-sm transition-all outline-none hover:-translate-y-0.5 hover:border-sky-600/50 hover:shadow-md focus-visible:ring-[3px] focus-visible:ring-ring/50 motion-reduce:transform-none",
                  active && "border-sky-600 bg-sky-600/5 ring-1 ring-sky-600",
                )}
              >
                <span className="flex items-start justify-between gap-2">
                  <span className="text-xs font-medium text-muted-foreground">
                    {p.institution} · {LEVEL_LABELS[p.level] ?? p.level}
                  </span>
                  {active && <CheckCircle2 className="size-4 shrink-0 text-sky-600" aria-hidden />}
                </span>
                <span className="font-medium">{p.name}</span>
                <span className="mt-auto flex flex-wrap gap-3 text-xs text-muted-foreground">
                  {p.duration_years && (
                    <span className="flex items-center gap-1">
                      <Clock className="size-3.5" aria-hidden /> {p.duration_years} an{p.duration_years > 1 && "s"}
                    </span>
                  )}
                  {p.speciality_count > 0 && (
                    <span className="flex items-center gap-1">
                      <GraduationCap className="size-3.5" aria-hidden /> {p.speciality_count} spécialité
                      {p.speciality_count > 1 && "s"}
                    </span>
                  )}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

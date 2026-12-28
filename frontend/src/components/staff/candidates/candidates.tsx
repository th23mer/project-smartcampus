"use client";

/** Tableau de suivi des candidats (SA-97) : dossiers, test, rendez-vous, filtres et fiche. */
import { useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, ClipboardList, FolderOpen, GraduationCap, Search, UsersRound } from "lucide-react";
import { Loading } from "@/components/app/loading";
import { Notice } from "@/components/app/notice";
import { StatusBadge } from "@/components/app/preregistration-status";
import { StatTile } from "@/components/app/stat-tile";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { APPOINTMENT_TYPE_LABELS } from "@/lib/api/appointments";
import {
  listTrackedCandidates,
  testLabel,
  type TrackedAppointment,
  type TrackedCandidate,
  type TrackedCandidatePage,
  type TrackingFilter,
} from "@/lib/api/candidate-tracking";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import { STATUS_LABELS, type PreregistrationStatus } from "@/lib/api/preregistrations";
import { listBankProgrammes, type BankProgramme } from "@/lib/api/qcm-bank";
import { useAuth } from "@/lib/auth/use-auth";
import { tunisDate, tunisTime } from "@/lib/dates/tunis";
import { visibleProgrammes } from "@/lib/qcm/bank";
import { cn } from "@/lib/utils";
import { CandidatePanel } from "./candidate-panel";

const READERS = ["iit_academic_lead", "isb_academic_lead", "interview_lead"];
const NO_FILTER: TrackingFilter = { search: "", status: "", programmeId: "", appointment: "", page: 1 };
const SEARCH_DELAY_MS = 300;

const TILES = [
  { status: "incomplete", label: "À compléter", icon: ClipboardList, tone: "amber" },
  { status: "under_review", label: "Dossiers vérifiés", icon: FolderOpen, tone: "sky" },
  { status: "interview_stage", label: "En entretien", icon: UsersRound, tone: "violet" },
  { status: "admitted", label: "Admis", icon: GraduationCap, tone: "emerald" },
] as const;

export function Candidates() {
  const { user } = useAuth();
  if (!user) return null;
  if (!user.roles.some((r) => READERS.includes(r))) {
    return (
      <Card>
        <CardContent className="text-sm">
          Le suivi des candidats est réservé aux responsables de formation et au responsable des entretiens.
        </CardContent>
      </Card>
    );
  }
  return <CandidateTable key={user.id} roles={user.roles} />;
}

function CandidateTable({ roles }: { roles: readonly string[] }) {
  const [programmes, setProgrammes] = useState<BankProgramme[]>([]);
  const [filter, setFilter] = useState<TrackingFilter>(NO_FILTER);
  /** La page affichée garde son filtre : on sait si elle est à jour. */
  const [result, setResult] = useState<{ filter: TrackingFilter; page: TrackedCandidatePage } | null>(null);
  const [error, setError] = useState<{ filter: TrackingFilter; text: string } | null>(null);
  const [opened, setOpened] = useState<TrackedCandidate | null>(null);

  useEffect(() => {
    // Sans cette liste, il manque seulement le filtre par formation.
    listBankProgrammes().then(
      (all) => setProgrammes(visibleProgrammes(all, roles)),
      () => undefined,
    );
  }, [roles]);

  useEffect(() => {
    let current = true;
    const timer = setTimeout(
      () =>
        listTrackedCandidates(filter).then(
          (page) => current && setResult({ filter, page }),
          (err) => current && setError({ filter, text: userMessage(apiErrorFromException(err)) }),
        ),
      filter.search ? SEARCH_DELAY_MS : 0,
    );
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [filter]);

  const change = (patch: Partial<TrackingFilter>) => setFilter((f) => ({ ...f, page: 1, ...patch }));
  const failure = error?.filter === filter ? error.text : null;
  const page = result?.page ?? null;
  const loading = result?.filter !== filter && !failure;
  const filtered = Boolean(filter.search || filter.status || filter.programmeId || filter.appointment);

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {TILES.map(({ status, label, icon, tone }) => (
          <StatTile
            key={status}
            icon={icon}
            label={label}
            tone={tone}
            value={page ? (page.counts[status] ?? 0) : null}
            active={filter.status === status}
            onClick={() => change({ status: filter.status === status ? "" : status })}
          />
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-52 flex-1">
          <Search className="pointer-events-none absolute start-3 top-2.5 size-4 text-muted-foreground" aria-hidden />
          <Input
            type="search"
            aria-label="Chercher un candidat"
            placeholder="Chercher un nom ou un e-mail"
            className="ps-9"
            maxLength={200}
            value={filter.search}
            onChange={(e) => change({ search: e.target.value })}
          />
        </div>
        <Select
          aria-label="État du dossier"
          className="w-auto"
          value={filter.status}
          onChange={(e) => change({ status: e.target.value as PreregistrationStatus | "" })}
        >
          <option value="">Tous les états</option>
          {Object.entries(STATUS_LABELS)
            .filter(([value]) => value !== "draft")
            .map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
        </Select>
        <Select
          aria-label="Formation"
          className="w-auto max-w-56"
          value={filter.programmeId}
          onChange={(e) => change({ programmeId: e.target.value })}
        >
          <option value="">Toutes les formations</option>
          {programmes.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </Select>
        <Select
          aria-label="Rendez-vous"
          className="w-auto"
          value={filter.appointment}
          onChange={(e) => change({ appointment: e.target.value as TrackingFilter["appointment"] })}
        >
          <option value="">Tous les rendez-vous</option>
          <option value="upcoming">À venir</option>
          <option value="to_choose">Créneau à choisir</option>
          <option value="none">Sans rendez-vous</option>
        </Select>
        {filtered && (
          <Button variant="ghost" onClick={() => setFilter(NO_FILTER)}>
            Effacer
          </Button>
        )}
      </div>

      {failure && (
        <div className="space-y-3">
          <Notice notice={{ tone: "error", text: failure }} />
          <Button size="sm" variant="outline" onClick={() => setFilter((f) => ({ ...f }))}>
            Réessayer
          </Button>
        </div>
      )}
      {!page && !failure && <Loading />}
      {page && !failure && (
        <section aria-label="Candidats" aria-busy={loading} className="space-y-3">
          <p className="text-sm text-muted-foreground" role="status">
            {page.meta.total_items === 0
              ? filtered
                ? "Aucun dossier ne correspond à ces filtres."
                : "Aucun dossier dans votre périmètre pour le moment."
              : `${page.meta.total_items} dossier${page.meta.total_items > 1 ? "s" : ""}`}
          </p>
          {page.items.length > 0 && (
            <div className={cn("overflow-x-auto rounded-xl border transition-opacity", loading && "opacity-60")}>
              <table className="w-full text-sm">
                <thead className="bg-muted/50 text-xs text-muted-foreground">
                  <tr className="[&>th]:px-4 [&>th]:py-2.5 [&>th]:text-start [&>th]:font-medium">
                    <th scope="col">Candidat</th>
                    <th scope="col" className="hidden md:table-cell">
                      Formation
                    </th>
                    <th scope="col">État</th>
                    <th scope="col" className="hidden lg:table-cell">
                      Test
                    </th>
                    <th scope="col" className="hidden sm:table-cell">
                      Rendez-vous
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {page.items.map((row) => (
                    <Row key={row.preregistration_id} row={row} onOpen={() => setOpened(row)} />
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {page.meta.total_pages > 1 && (
            <nav aria-label="Pages" className="flex items-center justify-end gap-2 text-sm">
              <Button
                size="icon-sm"
                variant="outline"
                aria-label="Page précédente"
                disabled={filter.page <= 1}
                onClick={() => change({ page: filter.page - 1 })}
              >
                <ChevronLeft className="rtl:rotate-180" />
              </Button>
              <span className="tabular-nums">
                {page.meta.page} / {page.meta.total_pages}
              </span>
              <Button
                size="icon-sm"
                variant="outline"
                aria-label="Page suivante"
                disabled={filter.page >= page.meta.total_pages}
                onClick={() => change({ page: filter.page + 1 })}
              >
                <ChevronRight className="rtl:rotate-180" />
              </Button>
            </nav>
          )}
        </section>
      )}
      {opened && <CandidatePanel row={opened} onClose={() => setOpened(null)} />}
    </div>
  );
}

const initials = (name: string) =>
  name
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0])
    .join("")
    .toUpperCase();

function Row({ row, onOpen }: { row: TrackedCandidate; onOpen: () => void }) {
  return (
    <tr
      onClick={onOpen}
      className="cursor-pointer transition-colors hover:bg-muted/40 [&>td]:px-4 [&>td]:py-3 [&>td]:align-middle"
    >
      <td>
        <div className="flex items-center gap-3">
          <span
            aria-hidden
            className="flex size-9 shrink-0 items-center justify-center rounded-full bg-violet-600/10 text-xs font-medium text-violet-700 dark:text-violet-300"
          >
            {initials(row.full_name)}
          </span>
          <div className="min-w-0">
            {/* Le bouton rend la ligne accessible au clavier ; son clic remonte à la ligne. */}
            <button
              type="button"
              className="rounded-sm text-start font-medium outline-none hover:underline focus-visible:ring-[3px] focus-visible:ring-ring/50"
            >
              {row.full_name}
            </button>
            <p className="truncate text-xs text-muted-foreground">{row.email}</p>
            <p className="text-xs text-muted-foreground md:hidden">{row.programme.name}</p>
          </div>
        </div>
      </td>
      <td className="hidden md:table-cell">
        {row.programme.name}
        <p className="text-xs text-muted-foreground">{row.academic_year}</p>
      </td>
      <td>
        <StatusBadge status={row.status} />
        {row.submitted_at && (
          <p className="mt-1 text-xs whitespace-nowrap text-muted-foreground">Soumis le {tunisDate(row.submitted_at)}</p>
        )}
      </td>
      <td className="hidden lg:table-cell">{testLabel(row)}</td>
      <td className="hidden sm:table-cell">
        <AppointmentCell appointment={row.appointment} />
      </td>
    </tr>
  );
}

function AppointmentCell({ appointment }: { appointment: TrackedAppointment | null }) {
  if (!appointment || appointment.status === "cancelled") return <span className="text-muted-foreground">Aucun</span>;
  return (
    <>
      <span className="whitespace-nowrap">
        {appointment.starts_at
          ? `${tunisDate(appointment.starts_at)}, ${tunisTime(appointment.starts_at)}`
          : "Créneau à choisir"}
      </span>
      <p className="text-xs text-muted-foreground">{APPOINTMENT_TYPE_LABELS[appointment.type]}</p>
    </>
  );
}

"use client";

/** Réservation : dossier, type de rendez-vous, créneau, confirmation. */
import { useEffect, useState } from "react";
import { CalendarCheck, GraduationCap, Loader2, Lock, MessagesSquare, UserCheck } from "lucide-react";
import { Loading } from "@/components/app/loading";
import { Notice } from "@/components/app/notice";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import {
  acceptSlot,
  APPOINTMENT_TYPE_LABELS,
  bookSlot,
  listFreeSlots,
  listOptions,
  MODE_LABELS,
  type Appointment,
  type AppointmentOption,
  type AppointmentType,
  type BlockedReason,
  type Slot,
} from "@/lib/api/appointments";
import { ApiError, apiErrorFromException, userMessage } from "@/lib/api/errors";
import type { Preregistration } from "@/lib/api/preregistrations";
import { tunisLongDay, tunisTime } from "@/lib/dates/tunis";
import { cn } from "@/lib/utils";
import { SlotCalendar } from "./slot-calendar";

const message = (err: unknown) => userMessage(apiErrorFromException(err));

const TYPES: { type: AppointmentType; icon: typeof GraduationCap; text: string }[] = [
  { type: "advisory", icon: MessagesSquare, text: "Poser tes questions à un responsable." },
  { type: "interview", icon: UserCheck, text: "Après le test, pour étudier ta candidature." },
  { type: "enrolment", icon: GraduationCap, text: "Finaliser ton inscription une fois admis." },
];

const BLOCKED: Record<BlockedReason, string> = {
  status: "Pas possible à cette étape du dossier.",
  mcq_required: "Termine d'abord ton test avec l'assistant.",
  mcq_report_pending: "Un responsable doit d'abord valider le rapport de ton test.",
  appointment_exists: "Tu as déjà un rendez-vous de ce type.",
};

export function Booking({
  files,
  appointments,
  onBooked,
}: {
  /** Dossiers en cours, au moins un. */
  files: Preregistration[];
  appointments: Appointment[];
  onBooked: (booked: Appointment) => void;
}) {
  const [fileId, setFileId] = useState(files[0].id);
  const file = files.find((f) => f.id === fileId) ?? files[0];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Prendre rendez-vous</CardTitle>
        <CardDescription>Choisis le type de rendez-vous, puis un créneau libre.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        {files.length > 1 && (
          <label className="block max-w-md space-y-1.5 text-sm font-medium">
            <span>Dossier</span>
            <Select value={file.id} onChange={(e) => setFileId(e.target.value)}>
              {files.map((f) => (
                <option key={f.id} value={f.id}>
                  {f.programme.name} ({f.academic_year})
                </option>
              ))}
            </Select>
          </label>
        )}
        <TypeChoice
          key={file.id}
          file={file}
          appointments={appointments.filter((a) => a.preregistration_id === file.id)}
          onBooked={onBooked}
        />
      </CardContent>
    </Card>
  );
}

function TypeChoice({
  file,
  appointments,
  onBooked,
}: {
  file: Preregistration;
  appointments: Appointment[];
  onBooked: (booked: Appointment) => void;
}) {
  const [options, setOptions] = useState<AppointmentOption[] | null>(null);
  const [type, setType] = useState<AppointmentType | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    listOptions(file.id).then(
      (found) => {
        if (!current) return;
        setOptions(found);
        // L'entretien d'abord : c'est lui qui fait avancer le dossier.
        const open = found.filter((o) => o.blocked_reason === null).map((o) => o.type);
        setType((["interview", "enrolment"] as const).find((t) => open.includes(t)) ?? null);
      },
      (err) => current && setError(message(err)),
    );
    return () => {
      current = false;
    };
  }, [file.id]);

  if (error) return <Notice notice={{ tone: "error", text: error }} />;
  if (!options) return <Loading />;
  return (
    <div className="space-y-5">
      <div className="grid gap-3 sm:grid-cols-3" role="group" aria-label="Type de rendez-vous">
        {TYPES.map(({ type: value, icon: Icon, text }) => {
          const reason = options.find((o) => o.type === value)?.blocked_reason ?? null;
          const active = value === type;
          return (
            <button
              key={value}
              type="button"
              disabled={reason !== null}
              aria-pressed={active}
              onClick={() => setType(value)}
              className={cn(
                "flex flex-col gap-2 rounded-xl border p-4 text-start text-sm transition-all outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50",
                reason === null
                  ? "shadow-sm hover:-translate-y-0.5 hover:border-sky-600/50 hover:shadow-md motion-reduce:transform-none"
                  : "bg-muted/40 text-muted-foreground",
                active && "border-sky-600 bg-sky-600/5 ring-1 ring-sky-600",
              )}
            >
              <span className="flex items-center gap-2 font-medium">
                {reason ? (
                  <Lock className="size-4" aria-hidden />
                ) : (
                  <Icon className="size-4 text-sky-600" aria-hidden />
                )}
                {APPOINTMENT_TYPE_LABELS[value]}
              </span>
              <span className="text-xs text-muted-foreground">{reason ? BLOCKED[reason] : text}</span>
            </button>
          );
        })}
      </div>
      {type && (
        <SlotChoice
          key={type}
          file={file}
          type={type}
          proposal={appointments.find((a) => a.type === type && a.status === "proposed") ?? null}
          onBooked={onBooked}
        />
      )}
    </div>
  );
}

function SlotChoice({
  file,
  type,
  proposal,
  onBooked,
}: {
  file: Preregistration;
  type: AppointmentType;
  /** Proposition du responsable : seuls ses créneaux sont au choix. */
  proposal: Appointment | null;
  onBooked: (booked: Appointment) => void;
}) {
  const [slots, setSlots] = useState<Slot[] | null>(null);
  const [version, setVersion] = useState(0);
  const [selected, setSelected] = useState<Slot | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    listFreeSlots(type, file.programme.institution).then(
      (found) => {
        if (!current) return;
        setSlots(proposal ? found.filter((s) => proposal.proposed_slot_ids.includes(s.id)) : found);
      },
      (err) => current && setError(message(err)),
    );
    return () => {
      current = false;
    };
  }, [type, file.programme.institution, proposal, version]);

  async function book(slot: Slot) {
    setBusy(true);
    setError(null);
    try {
      onBooked(await (proposal ? acceptSlot(proposal.id, slot.id) : bookSlot(file.id, slot.id)));
    } catch (err) {
      setBusy(false);
      setSelected(null);
      if (err instanceof ApiError && err.code === "SLOT_UNAVAILABLE") {
        setError("Ce créneau vient d'être pris. Voici ceux qui restent.");
        setVersion((v) => v + 1);
      } else {
        setError(message(err));
      }
    }
  }

  return (
    <div className="space-y-4 border-t pt-5 animate-in fade-in slide-in-from-top-1 motion-reduce:animate-none">
      {error && <Notice notice={{ tone: "error", text: error }} />}
      {proposal && <p className="text-sm">Le responsable te propose ces créneaux : choisis celui qui te convient.</p>}
      {!slots && !error && <Loading />}
      {slots?.length === 0 && (
        <p className="rounded-md border px-4 py-6 text-center text-sm text-muted-foreground">
          Aucun créneau libre pour le moment. Reviens plus tard : les responsables en publient régulièrement.
        </p>
      )}
      {slots && slots.length > 0 && (
        <SlotCalendar key={version} slots={slots} selected={selected} onSelect={setSelected} />
      )}
      {selected && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-sky-600/40 bg-sky-600/5 p-4 text-sm animate-in fade-in slide-in-from-bottom-2 motion-reduce:animate-none">
          <div>
            <p className="font-medium first-letter:uppercase">
              {tunisLongDay(selected.starts_at)}, {tunisTime(selected.starts_at)} – {tunisTime(selected.ends_at)}
            </p>
            <p className="text-muted-foreground">
              {APPOINTMENT_TYPE_LABELS[type]} · {[MODE_LABELS[selected.mode], selected.location].filter(Boolean).join(", ")}
            </p>
          </div>
          <Button disabled={busy} onClick={() => void book(selected)}>
            {busy ? <Loader2 className="animate-spin" /> : <CalendarCheck />} Réserver ce créneau
          </Button>
        </div>
      )}
    </div>
  );
}

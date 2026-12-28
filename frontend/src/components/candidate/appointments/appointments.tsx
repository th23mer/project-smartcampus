"use client";

/** Mes rendez-vous (SA-90) : à venir, réservation d'un créneau, historique. */
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { CalendarPlus, Check, Loader2, MapPin, Video } from "lucide-react";
import { Loading } from "@/components/app/loading";
import { Modal } from "@/components/app/modal";
import { Notice, type NoticeContent } from "@/components/app/notice";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import {
  APPOINTMENT_STATUS_LABELS,
  APPOINTMENT_TYPE_LABELS,
  downloadCalendar,
  listMyAppointments,
  MODE_LABELS,
  moveAppointment,
  type Appointment,
} from "@/lib/api/appointments";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import { listMyPreregistrations, type Preregistration } from "@/lib/api/preregistrations";
import { useAuth } from "@/lib/auth/use-auth";
import { tunisDate, tunisLongDay, tunisTime } from "@/lib/dates/tunis";
import { currentStage, STAGES } from "@/lib/preregistrations/progress";
import { Booking } from "./booking";

const message = (err: unknown) => userMessage(apiErrorFromException(err));
const isBooked = (a: Appointment) => a.status === "scheduled" || a.status === "confirmed";

export function Appointments() {
  const { user } = useAuth();
  return user ? <AppointmentsView key={user.id} /> : null;
}

interface Data {
  appointments: Appointment[];
  files: Preregistration[];
  /** Compte les relectures : la réservation repart de zéro après chaque changement. */
  version: number;
  /** Heure de la lecture, pour séparer les rendez-vous passés. */
  now: number;
}

function AppointmentsView() {
  const [data, setData] = useState<Data | null>(null);
  const [notice, setNotice] = useState<NoticeContent | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState<Appointment | null>(null);

  const refresh = useCallback(
    () =>
      Promise.all([listMyAppointments(), listMyPreregistrations()])
        .then(([appointments, files]) =>
          setData((d) => ({ appointments, files, version: (d?.version ?? 0) + 1, now: Date.now() })),
        )
        .catch((err) => setNotice({ tone: "error", text: message(err) })),
    [],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function act(id: string, action: () => Promise<unknown>, success: string | null) {
    setPending(id);
    setNotice(null);
    try {
      await action();
      if (success) {
        setNotice({ tone: "success", text: success });
        await refresh();
      }
    } catch (err) {
      setNotice({ tone: "error", text: message(err) });
    } finally {
      setPending(null);
    }
  }

  if (!data) return notice ? <Notice notice={notice} /> : <Loading />;
  const programmeOf = (a: Appointment) => data.files.find((f) => f.id === a.preregistration_id)?.programme.name;
  const upcoming = data.appointments
    .filter((a) => isBooked(a) && a.slot && Date.parse(a.slot.ends_at) > data.now)
    .sort((a, b) => Date.parse(a.slot?.starts_at ?? "") - Date.parse(b.slot?.starts_at ?? ""));
  const past = data.appointments.filter((a) => a.status !== "proposed" && !upcoming.includes(a));
  const openFiles = data.files.filter((f) => {
    const stage = currentStage(f.status);
    return stage !== null && stage < STAGES.length;
  });

  return (
    <div className="space-y-6">
      <Notice notice={notice} />
      {upcoming.length > 0 && (
        <section aria-label="Rendez-vous à venir" className="space-y-3">
          {upcoming.map((a) => (
            <UpcomingCard
              key={a.id}
              appointment={a}
              programme={programmeOf(a)}
              busy={pending === a.id}
              onConfirm={() =>
                void act(a.id, () => moveAppointment(a.id, "confirmed"), "Ta présence est confirmée. À bientôt !")
              }
              onCancel={() => setCancelling(a)}
              onCalendar={() => void act(a.id, () => downloadCalendar(a.id), null)}
            />
          ))}
        </section>
      )}
      {openFiles.length > 0 ? (
        <Booking
          key={data.version}
          files={openFiles}
          appointments={data.appointments}
          onBooked={() => {
            setNotice({ tone: "success", text: "Ton rendez-vous est réservé. Confirme ta présence ci-dessous." });
            void refresh();
          }}
        />
      ) : (
        <Card>
          <CardHeader>
            <CardTitle>Pas encore de dossier</CardTitle>
            <CardDescription>Un rendez-vous se prend pour une pré-inscription en cours.</CardDescription>
          </CardHeader>
          <CardContent>
            <Button asChild>
              <Link href="/candidat/pre-inscription">Commencer ma pré-inscription</Link>
            </Button>
          </CardContent>
        </Card>
      )}
      {past.length > 0 && (
        <details className="rounded-xl border p-4 text-sm">
          <summary className="cursor-pointer font-medium">Historique ({past.length})</summary>
          <ul className="mt-3 divide-y">
            {past.map((a) => (
              <li key={a.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
                <span>
                  {APPOINTMENT_TYPE_LABELS[a.type]}
                  <span className="block text-xs text-muted-foreground">
                    {[a.slot && `${tunisDate(a.slot.starts_at)}, ${tunisTime(a.slot.starts_at)}`, a.cancel_reason]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                </span>
                <Badge variant="outline">{APPOINTMENT_STATUS_LABELS[a.status]}</Badge>
              </li>
            ))}
          </ul>
        </details>
      )}
      {cancelling && (
        <CancelDialog
          appointment={cancelling}
          onClose={() => setCancelling(null)}
          onConfirm={(reason) => {
            const { id } = cancelling;
            setCancelling(null);
            void act(id, () => moveAppointment(id, "cancelled", reason), "Rendez-vous annulé : le créneau est libéré.");
          }}
        />
      )}
    </div>
  );
}

function UpcomingCard({
  appointment,
  programme,
  busy,
  onConfirm,
  onCancel,
  onCalendar,
}: {
  appointment: Appointment;
  programme: string | undefined;
  busy: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  onCalendar: () => void;
}) {
  const { slot } = appointment;
  if (!slot) return null;
  const [, day, month] = tunisLongDay(slot.starts_at).split(" ");
  const Icon = slot.mode === "online" ? Video : MapPin;
  return (
    <Card className="animate-in fade-in slide-in-from-bottom-2 motion-reduce:animate-none">
      <CardContent className="flex flex-wrap items-start gap-5">
        <div className="flex w-20 shrink-0 flex-col items-center rounded-xl bg-sky-600/10 py-3 text-sky-800 dark:text-sky-300">
          <span className="text-2xl font-semibold tabular-nums">{day}</span>
          <span className="text-xs">{month}</span>
        </div>
        <div className="min-w-52 flex-1 space-y-1 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold">{APPOINTMENT_TYPE_LABELS[appointment.type]}</h2>
            <Badge
              variant="outline"
              className={
                appointment.status === "confirmed"
                  ? "border-emerald-600/40 bg-emerald-600/10 text-emerald-800 dark:text-emerald-300"
                  : "border-amber-500/50 bg-amber-500/10 text-amber-800 dark:text-amber-300"
              }
            >
              {appointment.status === "confirmed" ? "Confirmé" : "À confirmer"}
            </Badge>
          </div>
          {programme && <p className="text-muted-foreground">{programme}</p>}
          <p className="first-letter:uppercase">
            {tunisLongDay(slot.starts_at)}, {tunisTime(slot.starts_at)} – {tunisTime(slot.ends_at)}
          </p>
          <p className="flex items-center gap-1.5 text-muted-foreground">
            <Icon className="size-4" aria-hidden /> {[MODE_LABELS[slot.mode], slot.location].filter(Boolean).join(", ")}
          </p>
          <div className="flex flex-wrap gap-2 pt-3">
            {appointment.status === "scheduled" && (
              <Button size="sm" disabled={busy} onClick={onConfirm}>
                {busy ? <Loader2 className="animate-spin" /> : <Check />} Confirmer ma présence
              </Button>
            )}
            <Button size="sm" variant="outline" disabled={busy} onClick={onCalendar}>
              <CalendarPlus /> Ajouter à mon agenda
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={onCancel}>
              Annuler
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

function CancelDialog({
  appointment,
  onConfirm,
  onClose,
}: {
  appointment: Appointment;
  onConfirm: (reason: string) => void;
  onClose: () => void;
}) {
  const [reason, setReason] = useState("");
  return (
    <Modal
      title="Annuler ce rendez-vous ?"
      description={`${APPOINTMENT_TYPE_LABELS[appointment.type]}. Le créneau sera proposé à d'autres candidats.`}
      onClose={onClose}
    >
      <label className="space-y-1.5 text-sm font-medium">
        <span>
          Motif <span className="font-normal text-muted-foreground">(facultatif)</span>
        </span>
        <Textarea maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
      </label>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Garder le rendez-vous
        </Button>
        <Button variant="destructive" onClick={() => onConfirm(reason.trim())}>
          Annuler le rendez-vous
        </Button>
      </div>
    </Modal>
  );
}

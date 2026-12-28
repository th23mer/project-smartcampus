/**
 * Rendez-vous du candidat (SA-75, SA-90) : `/appointments`, `/appointment-slots`.
 * Le backend décide de ce qui est réservable et verrouille le créneau ; ici, on affiche.
 */
import { newUuid } from "@/lib/auth/session";
import { api } from "./client";
import type { Paginated } from "./types";

export type AppointmentType = "interview" | "enrolment" | "advisory";
export type AppointmentStatus = "proposed" | "scheduled" | "confirmed" | "completed" | "cancelled" | "no_show";
export type AppointmentMode = "onsite" | "online";
export type BlockedReason = "status" | "mcq_required" | "mcq_report_pending" | "appointment_exists";

export interface Slot {
  id: string;
  type: AppointmentType;
  institution: string;
  starts_at: string;
  ends_at: string;
  mode: AppointmentMode;
  location: string | null;
  booked: number;
}

export interface Appointment {
  id: string;
  preregistration_id: string | null;
  type: AppointmentType;
  status: AppointmentStatus;
  slot: Slot | null;
  proposed_slot_ids: string[];
  cancel_reason: string | null;
}

export interface AppointmentOption {
  type: AppointmentType;
  /** `null` : réservable maintenant. */
  blocked_reason: BlockedReason | null;
}

export const APPOINTMENT_TYPE_LABELS: Record<AppointmentType, string> = {
  advisory: "Rendez-vous conseil",
  interview: "Entretien d'admission",
  enrolment: "Inscription administrative",
};

export const APPOINTMENT_STATUS_LABELS: Record<AppointmentStatus, string> = {
  proposed: "Créneau à choisir",
  scheduled: "Réservé",
  confirmed: "Confirmé",
  completed: "Effectué",
  cancelled: "Annulé",
  no_show: "Absent",
};

export const MODE_LABELS: Record<AppointmentMode, string> = { onsite: "Sur place", online: "En ligne" };

async function listAll<T>(path: string, query: Record<string, string>): Promise<T[]> {
  const items: T[] = [];
  for (let page = 1; ; page += 1) {
    const found = await api.get<Paginated<T>>(path, { query: { ...query, page, page_size: 100 } });
    items.push(...found.items);
    if (page >= found.meta.total_pages) return items;
  }
}

export const listMyAppointments = () => listAll<Appointment>("/appointments", {});

export function listOptions(preregistrationId: string): Promise<AppointmentOption[]> {
  return api.get("/appointments/options", { query: { preregistration_id: preregistrationId } });
}

/** Créneaux libres et à venir de l'établissement de la formation. */
export async function listFreeSlots(type: AppointmentType, institution: string): Promise<Slot[]> {
  const slots = await listAll<Slot>("/appointment-slots", { type });
  return slots.filter((s) => s.institution === institution && s.booked === 0);
}

const path = (id: string) => `/appointments/${encodeURIComponent(id)}`;

export function bookSlot(preregistrationId: string, slotId: string): Promise<Appointment> {
  return api.post(
    "/appointments",
    { preregistration_id: preregistrationId, slot_id: slotId },
    { idempotencyKey: newUuid() },
  );
}

/** Choisit un des créneaux proposés par le responsable. */
export function acceptSlot(appointmentId: string, slotId: string): Promise<Appointment> {
  return api.post(`${path(appointmentId)}/book`, { slot_id: slotId }, { idempotencyKey: newUuid() });
}

export function moveAppointment(id: string, target: "confirmed" | "cancelled", reason?: string): Promise<Appointment> {
  return api.post(
    `${path(id)}/transitions`,
    { target_status: target, ...(reason ? { reason } : {}) },
    { idempotencyKey: newUuid() },
  );
}

export async function downloadCalendar(id: string): Promise<void> {
  const response = await api.raw(`${path(id)}/calendar.ics`);
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = "rendez-vous.ics";
  link.click();
  URL.revokeObjectURL(url);
}

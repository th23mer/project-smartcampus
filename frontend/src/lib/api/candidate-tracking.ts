/** Suivi des candidats (SA-97) : `/candidate-tracking`, en lecture seule, limité au périmètre du compte. */
import type { AppointmentMode, AppointmentStatus, AppointmentType } from "./appointments";
import type { CandidateProfile } from "./candidate-profile";
import { api } from "./client";
import type { Preregistration, PreregistrationStatus } from "./preregistrations";
import type { Paginated } from "./types";

export type TestStatus = "generated" | "assigned" | "in_progress" | "submitted" | "graded" | "expired" | "cancelled";
export type AppointmentFilter = "upcoming" | "to_choose" | "none";

export interface TrackedAppointment {
  id: string;
  type: AppointmentType;
  status: AppointmentStatus;
  starts_at: string | null;
  ends_at: string | null;
  mode: AppointmentMode | null;
  location: string | null;
}

export interface TrackedCandidate {
  preregistration_id: string;
  full_name: string;
  email: string;
  programme: Preregistration["programme"];
  academic_year: string;
  entry_level: number;
  status: PreregistrationStatus;
  submitted_at: string | null;
  updated_at: string;
  test_status: TestStatus | null;
  report_validated: boolean;
  appointment: TrackedAppointment | null;
}

export interface TrackedCandidateDetail extends TrackedCandidate {
  profile: CandidateProfile;
  appointments: TrackedAppointment[];
}

export interface TrackedCandidatePage extends Paginated<TrackedCandidate> {
  /** Dossiers par état, avec les mêmes filtres sauf l'état. */
  counts: Partial<Record<PreregistrationStatus, number>>;
}

export interface TrackingFilter {
  search: string;
  status: PreregistrationStatus | "";
  programmeId: string;
  appointment: AppointmentFilter | "";
  page: number;
}

export function listTrackedCandidates(filter: TrackingFilter): Promise<TrackedCandidatePage> {
  return api.get("/candidate-tracking", {
    query: {
      q: filter.search.trim() || null,
      status: filter.status || null,
      programme_id: filter.programmeId || null,
      appointment: filter.appointment || null,
      page: filter.page,
    },
  });
}

export function getTrackedCandidate(preregistrationId: string): Promise<TrackedCandidateDetail> {
  return api.get(`/candidate-tracking/${encodeURIComponent(preregistrationId)}`);
}

/** État du test, en un libellé. */
export function testLabel(row: Pick<TrackedCandidate, "test_status" | "report_validated">): string {
  if (row.report_validated) return "Rapport validé";
  switch (row.test_status) {
    case null:
      return "Pas de test";
    case "graded":
      return "Rapport à valider";
    case "submitted":
      return "Terminé, en correction";
    case "in_progress":
      return "En cours";
    case "expired":
      return "Expiré";
    case "cancelled":
      return "Annulé";
    default:
      return "À passer";
  }
}

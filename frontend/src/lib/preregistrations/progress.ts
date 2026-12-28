/** Avancement d'un dossier et ton de son état, pour l'affichage (candidat et staff). */
import type { PreregistrationStatus } from "@/lib/api/preregistrations";

export const STAGES = ["Dossier", "Test", "Entretien", "Décision", "Inscription"] as const;

const STAGE_OF: Record<PreregistrationStatus, number | null> = {
  draft: 0,
  submitted: 0,
  incomplete: 0,
  under_review: 1,
  interview_stage: 2,
  decision_pending: 3,
  waitlisted: 3,
  admitted: 4,
  enrolled: STAGES.length,
  rejected: null,
  withdrawn: null,
  abandoned: null,
};

/** Étape en cours (0 à 4), 5 si tout est fait, `null` si le dossier est clos sans inscription. */
export const currentStage = (status: PreregistrationStatus) => STAGE_OF[status];

export type StatusTone = "neutral" | "sky" | "amber" | "emerald" | "muted";

export function statusTone(status: PreregistrationStatus): StatusTone {
  if (status === "incomplete" || status === "waitlisted") return "amber";
  if (status === "admitted" || status === "enrolled") return "emerald";
  if (currentStage(status) === null) return "muted";
  return status === "draft" ? "neutral" : "sky";
}

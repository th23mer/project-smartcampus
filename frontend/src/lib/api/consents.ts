/**
 * Consentements du candidat (SA-5 : `GET /candidates/me/consents`, `PUT .../{consent_type}`).
 * Jamais pré-cochés : un type jamais renseigné revient `granted: false`. Retrait immédiat.
 */
import { api } from "./client";

export type ConsentType =
  | "terms_accepted"
  | "data_processing"
  | "contact_by_email"
  | "conversation_link"
  | "raw_conversation_access"
  | "parent_share"
  | "model_improvement";

export interface Consent {
  consent_type: ConsentType;
  granted: boolean;
  recorded_at: string | null;
  editable: boolean;
}

/** Libellés et explications des consentements modifiables depuis l'espace candidat. */
export const CONSENT_TEXTS: Partial<Record<ConsentType, { label: string; help: string }>> = {
  model_improvement: {
    label: "Aider à améliorer l'assistant",
    help: "Mes conversations, anonymisées (nom, e-mail, téléphone et CIN masqués), et mes avis 👍/👎 peuvent servir à entraîner l'assistant. Je peux retirer cet accord à tout moment : il prend effet immédiatement.",
  },
  raw_conversation_access: {
    label: "Accès du staff à mes conversations",
    help: "Les responsables peuvent lire le texte complet de mes échanges (sinon : synthèses seulement).",
  },
  contact_by_email: {
    label: "Être contacté par e-mail",
    help: "Rappels et suivi de mon dossier par e-mail.",
  },
};

export function listMyConsents(): Promise<Consent[]> {
  return api.get<Consent[]>("/candidates/me/consents");
}

export function setMyConsent(type: ConsentType, granted: boolean): Promise<Consent> {
  return api.put<Consent>(`/candidates/me/consents/${encodeURIComponent(type)}`, { granted });
}

/** Consentements affichés dans l'espace candidat : modifiables et documentés, dans l'ordre des textes. */
export function editableConsents(all: Consent[]): Consent[] {
  const order = Object.keys(CONSENT_TEXTS) as ConsentType[];
  return order
    .map((t) => all.find((c) => c.consent_type === t && c.editable))
    .filter((c): c is Consent => Boolean(c));
}

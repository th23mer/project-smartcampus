/**
 * Pré-inscriptions du candidat connecté (SA-74) : `GET /preregistrations`, `GET /{id}` et
 * `POST /{id}/transitions`, et ses pièces (`/{id}/documents`). Le contrôle du dossier est fait par le backend, jamais ici.
 */
import { newUuid } from "@/lib/auth/session";
import { api } from "./client";

export type PreregistrationStatus =
  | "draft"
  | "submitted"
  | "incomplete"
  | "under_review"
  | "interview_stage"
  | "decision_pending"
  | "waitlisted"
  | "admitted"
  | "enrolled"
  | "rejected"
  | "withdrawn"
  | "abandoned";

export interface Preregistration {
  id: string;
  programme: { id: string; code: string; name: string; institution: string; level: string };
  academic_year: string;
  entry_level: number;
  status: PreregistrationStatus;
  /** Contrôle en direct : seulement sur la fiche d'un brouillon ou d'un dossier incomplet. */
  completeness: { complete: boolean; missing: { field: string; message: string }[] } | null;
  submitted_at: string | null;
}

export const STATUS_LABELS: Record<PreregistrationStatus, string> = {
  draft: "Brouillon",
  submitted: "Soumise",
  incomplete: "À compléter",
  under_review: "Dossier vérifié",
  interview_stage: "Entretien",
  decision_pending: "Décision en attente",
  waitlisted: "Liste d'attente",
  admitted: "Admis",
  enrolled: "Inscrit",
  rejected: "Refusée",
  withdrawn: "Retirée",
  abandoned: "Abandonnée",
};

/** Le candidat peut encore compléter et soumettre son dossier. */
export function canSubmit(p: Preregistration): boolean {
  return p.status === "draft" || p.status === "incomplete";
}

/** Mes dossiers ; la fiche est relue pour ceux à soumettre, car la liste n'a pas les manques. */
export async function listMyPreregistrations(): Promise<Preregistration[]> {
  const page = await api.get<{ items: Preregistration[] }>("/preregistrations", { query: { page_size: 100 } });
  return Promise.all(
    page.items.map((p) =>
      canSubmit(p) ? api.get<Preregistration>(`/preregistrations/${encodeURIComponent(p.id)}`) : p,
    ),
  );
}

export function submitPreregistration(id: string): Promise<Preregistration> {
  return api.post<Preregistration>(
    `/preregistrations/${encodeURIComponent(id)}/transitions`,
    { target_status: "submitted" },
    { idempotencyKey: newUuid() },
  );
}

export type DocumentType = "bac_transcript" | "diploma" | "grade_transcript";

export interface PreregistrationDocuments {
  /** Pièces exigées par le backend, selon le profil. */
  required: { doc_type: DocumentType; label: string; deposited: boolean }[];
  items: {
    id: string;
    doc_type: DocumentType;
    file_name: string;
    review_status: "pending" | "accepted" | "rejected";
    rejection_reason: string | null;
    removable: boolean;
  }[];
}

/** Limite du backend (10 Mo) : contrôlée ici aussi pour éviter un envoi inutile. */
export const MAX_DOCUMENT_BYTES = 10 * 1024 * 1024;

const documentsPath = (id: string) => `/preregistrations/${encodeURIComponent(id)}/documents`;

export function getDocuments(id: string): Promise<PreregistrationDocuments> {
  return api.get<PreregistrationDocuments>(documentsPath(id));
}

export async function uploadDocument(id: string, type: DocumentType, file: File): Promise<void> {
  const form = new FormData();
  form.append("file", file);
  form.append("metadata", JSON.stringify({ doc_type: type }));
  await api.post(documentsPath(id), form, { idempotencyKey: newUuid() });
}

export function deleteDocument(id: string, documentId: string): Promise<void> {
  return api.delete<void>(`${documentsPath(id)}/${encodeURIComponent(documentId)}`);
}

/**
 * Rapports de test (SA-80) : `GET /qcm-results`, `GET /qcms/{id}/result`,
 * `POST .../result/validate` et `.../result/retry`. Réservés au staff.
 */
import { api } from "./client";

export type ReportState = "in_preparation" | "waiting_for_model" | "failed" | "to_validate" | "validated";
export type ReportLevel = "solid" | "satisfactory" | "to_strengthen";

export interface QcmReportSummary {
  qcm_id: string;
  preregistration_id: string;
  candidate_name: string;
  programme_name: string;
  submitted_at: string | null;
  state: ReportState;
  state_reason: string | null;
  score: number | null;
  level: ReportLevel | null;
  validated_at: string | null;
}

export interface Finding {
  topic: string;
  reason: string;
  text: string | null;
}

export interface InterviewPoint {
  topic: string;
  reason: string;
  question: string | null;
}

export interface CriterionResult {
  key: string;
  label: string;
  weight_percent: number;
  earned: number;
  possible: number;
  percent: number | null;
  measured: boolean;
}

export interface ReportItem {
  position: number;
  question_type: "choice" | "open";
  criterion_key: string;
  stem: string;
  options: { key: string; text: string }[];
  answer_keys: string[] | null;
  correct_keys: string[];
  is_correct: boolean | null;
  answer_text: string | null;
  reliable: boolean;
  issue: string | null;
  elements: { label: string; present: boolean; quote: string | null }[];
}

export interface QcmReport extends QcmReportSummary {
  max_score: number;
  overview: string | null;
  criteria: CriterionResult[];
  strengths: Finding[];
  difficulties: Finding[];
  interview_points: InterviewPoint[];
  items: ReportItem[];
  generated_by_model: string | null;
  prompt_version: string | null;
}

export interface ReportPage {
  items: QcmReportSummary[];
  total: number;
}

export const STATE_LABELS: Record<ReportState, string> = {
  in_preparation: "En préparation",
  waiting_for_model: "En attente du modèle",
  failed: "Échec",
  to_validate: "À valider",
  validated: "Validé",
};

export const LEVEL_LABELS: Record<ReportLevel, string> = {
  solid: "Solide",
  satisfactory: "Satisfaisant",
  to_strengthen: "À renforcer",
};

/** Le rapport existe : on peut l'ouvrir. */
export function isReady(report: QcmReportSummary): boolean {
  return report.state === "to_validate" || report.state === "validated";
}

/** Texte d'une réponse à choix : « B. 36 », ou « — » si la clé est inconnue. */
export function optionText(item: ReportItem, keys: string[] | null): string {
  const texts = item.options.filter((o) => keys?.includes(o.key)).map((o) => `${o.key}. ${o.text}`);
  return texts.join(", ") || "—";
}

export function listReports(): Promise<ReportPage> {
  return api.get<ReportPage>("/qcm-results?page_size=100");
}

export function getReport(id: string): Promise<QcmReport> {
  return api.get<QcmReport>(`/qcms/${encodeURIComponent(id)}/result`);
}

export function validateReport(id: string): Promise<QcmReport> {
  return api.post<QcmReport>(`/qcms/${encodeURIComponent(id)}/result/validate`);
}

export function retryReport(id: string): Promise<QcmReportSummary> {
  return api.post<QcmReportSummary>(`/qcms/${encodeURIComponent(id)}/result/retry`);
}

/**
 * Banque de questions et critères de notation (SA-78) : `/qcm-questions`, `/qcm-criteria`.
 * Réservé au staff : les questions contiennent le corrigé.
 */
import { newUuid } from "@/lib/auth/session";
import { api } from "./client";
import type { Paginated } from "./types";

export type QuestionStatus = "draft" | "validated" | "retired";
export type QuestionType = "choice" | "open";

export interface QuestionOption {
  key: string;
  text: string;
}

export interface QcmQuestion {
  id: string;
  /** `null` : question commune à toutes les formations. */
  programme_id: string | null;
  programme_code: string | null;
  speciality_id: string | null;
  question_type: QuestionType;
  topic: string;
  criterion_key: string | null;
  difficulty: number;
  stem: string;
  options: QuestionOption[];
  correct_keys: string[];
  expected_points: string[];
  explanation: string | null;
  origin: "staff" | "ai_generated";
  generator_model: string | null;
  status: QuestionStatus;
  validated_at: string | null;
}

/** Champs saisis dans le formulaire, communs à la création et à la correction. */
export interface QuestionBody {
  question_type: QuestionType;
  topic: string;
  criterion_key: string;
  difficulty: number;
  stem: string;
  options: QuestionOption[];
  correct_keys: string[];
  expected_points: string[];
  explanation: string | null;
}

export interface Criterion {
  key: string;
  label_fr: string;
  description_fr: string | null;
  weight_percent: number;
}

export interface Criteria {
  programme_id: string;
  programme_code: string;
  items: Criterion[];
  total_percent: number;
}

/** Formation publiée (catalogue public). */
export interface BankProgramme {
  id: string;
  code: string;
  name: string;
  institution: string;
}

const PAGE_SIZE = 100;

async function listAll<T>(path: string, query: Record<string, string | boolean>): Promise<T[]> {
  const items: T[] = [];
  for (let page = 1; ; page += 1) {
    const found = await api.get<Paginated<T>>(path, { query: { ...query, page, page_size: PAGE_SIZE } });
    items.push(...found.items);
    if (page >= found.meta.total_pages) return items;
  }
}

export const listBankProgrammes = () => listAll<BankProgramme>("/catalogue/programmes", {});

/** Toutes les questions d'une formation, ou les questions communes (`null`). */
export function listQuestions(programmeId: string | null): Promise<QcmQuestion[]> {
  return listAll<QcmQuestion>("/qcm-questions", programmeId ? { programme_id: programmeId } : { common: true });
}

export function createQuestion(programmeId: string | null, body: QuestionBody): Promise<QcmQuestion> {
  return api.post("/qcm-questions", { programme_id: programmeId, ...body }, { idempotencyKey: newUuid() });
}

const path = (id: string) => `/qcm-questions/${encodeURIComponent(id)}`;

export function updateQuestion(id: string, body: QuestionBody): Promise<QcmQuestion> {
  return api.patch(path(id), body, { idempotencyKey: newUuid() });
}

export function validateQuestion(id: string): Promise<QcmQuestion> {
  return api.post(`${path(id)}/validate`, undefined, { idempotencyKey: newUuid() });
}

export function retireQuestion(id: string, reason: string): Promise<QcmQuestion> {
  return api.patch(path(id), { status: "retired", ...(reason ? { reason } : {}) }, { idempotencyKey: newUuid() });
}

export function getCriteria(programmeId: string): Promise<Criteria> {
  return api.get(`/qcm-criteria/${encodeURIComponent(programmeId)}`);
}

export function saveCriteria(programmeId: string, items: Criterion[]): Promise<Criteria> {
  return api.put(`/qcm-criteria/${encodeURIComponent(programmeId)}`, { items }, { idempotencyKey: newUuid() });
}

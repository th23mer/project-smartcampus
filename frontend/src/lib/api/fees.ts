/**
 * Frais de scolarité, côté staff (`/staff/catalogue/fee-schedules`).
 * Les montants sont des chaînes décimales ; le total annuel est toujours celui du serveur.
 */
import { newUuid } from "@/lib/auth/session";
import { api } from "./client";
import type { Paginated } from "./types";

export interface Money {
  amount: string;
  currency: string;
}

export type FeeStatus = "draft" | "published" | "archived";
export type StudentCategory = "tunisian" | "foreign";

export interface PaymentPlan {
  id: string;
  code: string;
  label_fr: string;
  installment_count: number;
  discount_rate: string;
  installments: { id: string; amount: Money; due_date: string | null; due_label_fr: string | null }[];
}

export interface FeeSchedule {
  id: string;
  programme_id: string;
  speciality_id: string | null;
  study_year: number | null;
  student_category: StudentCategory;
  academic_year: string;
  currency: string;
  registration_fee: Money;
  tuition_fee: Money;
  /** Saisie d'origine quand la scolarité est donnée par mois ; `tuition_fee` en découle. */
  tuition_per_month: Money | null;
  tuition_months: number | null;
  other_fees: Money;
  other_fees_label_fr: string | null;
  annual_total: Money;
  notes_fr: string | null;
  payment_plans: PaymentPlan[];
  publication_status: FeeStatus;
  valid_from: string | null;
  /** Exclu. */
  valid_to: string | null;
  etag: string;
}

/** Corps d'une modification ; la création ajoute `programme_id`. */
export interface FeeBody {
  speciality_id: string | null;
  study_year: number | null;
  student_category: StudentCategory;
  academic_year: string;
  registration_fee: Money;
  tuition_fee?: Money;
  tuition_per_month?: Money & { months: number };
  other_fees: Money | null;
  other_fees_label_fr: string | null;
  notes_fr: string | null;
  valid_from: string | null;
  valid_to: string | null;
}

export interface FeeImportRow {
  line: number;
  action: "create" | "update" | "unchanged" | "error";
  programme_code: string | null;
  speciality_code: string | null;
  academic_year: string | null;
  study_year: number | null;
  student_category: string | null;
  tuition_fee: Money | null;
  annual_total: Money | null;
  changes: string[];
  warnings: string[];
  errors: { column: string | null; message: string }[];
}

export interface FeeImportReport {
  applied: boolean;
  fingerprint: string;
  created: number;
  updated: number;
  unchanged: number;
  invalid: number;
  rows: FeeImportRow[];
}

export interface ProgrammeOption {
  id: string;
  code: string;
  name_fr: string;
  duration_years: number;
  publication_status: FeeStatus;
}

export interface SpecialityOption {
  id: string;
  programme_id: string;
  code: string;
  name_fr: string;
  publication_status: FeeStatus;
}

const BASE = "/staff/catalogue/fee-schedules";
const PAGE_SIZE = 100;

export interface FeeFilters {
  programme_id?: string;
  academic_year?: string;
  publication_status?: FeeStatus;
}

export function listFees(filters: FeeFilters, page = 1): Promise<Paginated<FeeSchedule>> {
  return api.get(BASE, {
    query: {
      page,
      page_size: 50,
      programme_id: filters.programme_id || undefined,
      academic_year: filters.academic_year || undefined,
      publication_status: filters.publication_status || undefined,
    },
  });
}

/** Toutes les pages d'une petite liste de référence. */
async function listAll<T>(path: string): Promise<T[]> {
  const items: T[] = [];
  for (let page = 1; ; page += 1) {
    const found = await api.get<Paginated<T>>(path, { query: { page, page_size: PAGE_SIZE } });
    items.push(...found.items);
    if (page >= found.meta.total_pages) return items;
  }
}

export const listProgrammes = () => listAll<ProgrammeOption>("/staff/catalogue/programmes");
export const listSpecialities = () => listAll<SpecialityOption>("/staff/catalogue/specialities");

export function createFee(programmeId: string, body: FeeBody): Promise<FeeSchedule> {
  return api.post(BASE, { programme_id: programmeId, ...body }, { idempotencyKey: newUuid() });
}

export function updateFee(fee: FeeSchedule, body: FeeBody): Promise<FeeSchedule> {
  return api.patch(`${BASE}/${fee.id}`, body, { headers: { "If-Match": fee.etag } });
}

export function deleteFee(fee: FeeSchedule): Promise<void> {
  return api.delete(`${BASE}/${fee.id}`, { headers: { "If-Match": fee.etag } });
}

export function publishFee(fee: FeeSchedule, replaceCurrent: boolean): Promise<FeeSchedule> {
  return api.post(
    `${BASE}/${fee.id}/publish`,
    { replace_current: replaceCurrent },
    { headers: { "If-Match": fee.etag }, idempotencyKey: newUuid() },
  );
}

export function archiveFee(fee: FeeSchedule): Promise<FeeSchedule> {
  return api.post(
    `${BASE}/${fee.id}/archive`,
    {},
    { headers: { "If-Match": fee.etag }, idempotencyKey: newUuid() },
  );
}

/** Copie une grille publiée (et ses plans de paiement) en brouillon. */
export function newFeeVersion(fee: FeeSchedule): Promise<FeeSchedule> {
  return api.post(`${BASE}/${fee.id}/new-version`, {}, { idempotencyKey: newUuid() });
}

export function deletePaymentPlan(fee: FeeSchedule, planId: string): Promise<void> {
  return api.delete(`/staff/catalogue/payment-plans/${planId}`, { headers: { "If-Match": fee.etag } });
}

/** Sans empreinte : aperçu, rien n'est écrit. Avec : enregistre exactement cet aperçu. */
export function importFees(file: File, fingerprint?: string): Promise<FeeImportReport> {
  const body = new FormData();
  body.append("file", file);
  return api.post(`${BASE}/import`, body, { query: { fingerprint }, idempotencyKey: newUuid() });
}

export async function downloadFeeTemplate(withCurrent: boolean): Promise<Blob> {
  const response = await api.raw(`${BASE}/import-template`, { query: { with_current: withCurrent } });
  return response.blob();
}

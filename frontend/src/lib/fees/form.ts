/**
 * Formulaire d'une grille de frais : lecture des montants, contrôles et corps envoyé, sans React.
 * Calculs en millimes entiers, jamais en flottants. Le total affiché avant l'enregistrement est une
 * aide à la relecture : le montant officiel est celui que le serveur calcule.
 */
import type { FeeBody, FeeSchedule, Money, StudentCategory } from "@/lib/api/fees";
import type { ValidationIssue } from "@/lib/api/types";

/** Plus grand montant accepté par le serveur, en millimes. */
const MAX_MILLIMES = 999_999_999_999;

export const STATUS_LABELS = { draft: "Brouillon", published: "Publiée", archived: "Archivée" } as const;
export const CATEGORY_LABELS: Record<StudentCategory, string> = {
  tunisian: "Étudiants tunisiens",
  foreign: "Étudiants étrangers",
};

/** Tout est en texte, comme saisi ; "" = non renseigné. */
export interface FeeForm {
  programme_id: string;
  speciality_id: string;
  study_year: string;
  student_category: StudentCategory;
  academic_year: string;
  currency: string;
  registration: string;
  tuition_mode: "year" | "month";
  tuition_year: string;
  tuition_month: string;
  months: string;
  other: string;
  other_label: string;
  notes: string;
  valid_from: string;
  valid_to: string;
}

export type FeeErrors = Partial<Record<keyof FeeForm, string>>;

export const EMPTY_FEE: FeeForm = {
  programme_id: "",
  speciality_id: "",
  study_year: "",
  student_category: "tunisian",
  academic_year: "",
  currency: "TND",
  registration: "",
  tuition_mode: "year",
  tuition_year: "",
  tuition_month: "",
  months: "",
  other: "",
  other_label: "",
  notes: "",
  valid_from: "",
  valid_to: "",
};

/** Montant saisi → millimes, ou message d'erreur. Mêmes règles que l'import de fichier. */
export function parseAmount(text: string): number | string {
  const raw = text.replace(/\s/g, "");
  if (!/^\d+([.,]\d+)?$/.test(raw)) return "Montant illisible : écrire par exemple 1234,500.";
  const [whole, decimals = ""] = raw.split(/[.,]/);
  if (/^[1-9]\d{0,2}[.,]\d{3}$/.test(raw)) {
    return `Montant ambigu : écrire ${whole}${decimals} pour les milliers, ou ${whole},${decimals}0 pour les décimales.`;
  }
  if (/[^0]/.test(decimals.slice(3))) return "Au plus 3 décimales.";
  const millimes = Number(whole) * 1000 + Number(decimals.slice(0, 3).padEnd(3, "0"));
  return millimes > MAX_MILLIMES ? "Montant trop grand." : millimes;
}

export const toAmount = (millimes: number): string =>
  `${Math.floor(millimes / 1000)}.${String(millimes % 1000).padStart(3, "0")}`;

/** « 6007.500 » + TND → « 6 007,500 TND ». */
export function formatMoney({ amount, currency }: Money): string {
  const [whole, decimals = ""] = amount.split(".");
  return `${whole.replace(/\B(?=(\d{3})+$)/g, " ")},${decimals.padEnd(3, "0")} ${currency}`;
}

/** Montant du serveur → texte du champ, que `parseAmount` relit à l'identique. */
export function amountToInput(amount: string): string {
  const [whole, decimals = ""] = amount.split(".");
  const short = decimals.replace(/0+$/, "");
  if (!short) return whole;
  const text = `${whole},${short}`;
  return typeof parseAmount(text) === "number" ? text : `${text}0`;
}

export function fromFee(fee: FeeSchedule): FeeForm {
  const monthly = fee.tuition_per_month;
  return {
    programme_id: fee.programme_id,
    speciality_id: fee.speciality_id ?? "",
    study_year: fee.study_year === null ? "" : String(fee.study_year),
    student_category: fee.student_category,
    academic_year: fee.academic_year,
    currency: fee.currency,
    registration: amountToInput(fee.registration_fee.amount),
    tuition_mode: monthly ? "month" : "year",
    tuition_year: monthly ? "" : amountToInput(fee.tuition_fee.amount),
    tuition_month: monthly ? amountToInput(monthly.amount) : "",
    months: fee.tuition_months === null ? "" : String(fee.tuition_months),
    other: Number(fee.other_fees.amount) === 0 ? "" : amountToInput(fee.other_fees.amount),
    other_label: fee.other_fees_label_fr ?? "",
    notes: fee.notes_fr ?? "",
    valid_from: fee.valid_from ?? "",
    valid_to: fee.valid_to ?? "",
  };
}

function monthCount(text: string): number | null {
  const months = /^\d{1,2}$/.test(text.trim()) ? Number(text) : 0;
  return months >= 1 && months <= 12 ? months : null;
}

/** Scolarité annuelle et total en millimes ; `null` tant que la saisie est incomplète. */
export function computeTotals(form: FeeForm): { tuition: number; total: number } | null {
  const registration = parseAmount(form.registration);
  const other = form.other.trim() ? parseAmount(form.other) : 0;
  const base = parseAmount(form.tuition_mode === "month" ? form.tuition_month : form.tuition_year);
  const months = form.tuition_mode === "month" ? monthCount(form.months) : 1;
  if (typeof registration === "string" || typeof other === "string" || typeof base === "string" || !months) return null;
  return { tuition: base * months, total: registration + base * months + other };
}

export function validateFee(form: FeeForm): FeeErrors {
  const errors: FeeErrors = {};
  const amount = (field: "registration" | "tuition_year" | "tuition_month" | "other") => {
    const value = form[field].trim() ? parseAmount(form[field]) : "Montant obligatoire.";
    if (typeof value === "string") errors[field] = value;
    return value;
  };
  if (!form.programme_id) errors.programme_id = "Choisir une formation.";
  const year = /^(\d{4})-(\d{4})$/.exec(form.academic_year.trim());
  if (!year || Number(year[2]) !== Number(year[1]) + 1) errors.academic_year = "Format attendu : 2026-2027.";
  if (!/^[A-Z]{3}$/.test(form.currency.trim().toUpperCase())) errors.currency = "Code à 3 lettres, par exemple TND.";
  amount("registration");
  if (form.tuition_mode === "month") {
    if (amount("tuition_month") === 0) errors.tuition_month = "Le montant par mois doit être positif.";
    if (!monthCount(form.months)) errors.months = "Nombre de mois, de 1 à 12.";
    const totals = computeTotals(form);
    if (totals && totals.tuition > MAX_MILLIMES) errors.tuition_month = "Montant annuel trop grand.";
  } else {
    amount("tuition_year");
  }
  if (form.other.trim()) {
    const other = amount("other");
    if (typeof other === "number" && other > 0 && !form.other_label.trim()) {
      errors.other_label = "Préciser à quoi correspondent les autres frais.";
    }
  }
  if (form.valid_from && form.valid_to && form.valid_to <= form.valid_from) {
    errors.valid_to = "La fin doit être après le début.";
  }
  return errors;
}

/** Corps complet : tous les montants partent ensemble, dans la même devise. Saisie déjà validée. */
export function toFeeBody(form: FeeForm): FeeBody {
  const currency = form.currency.trim().toUpperCase();
  const money = (text: string): Money => {
    const value = parseAmount(text);
    if (typeof value === "string") throw new Error(value);
    return { amount: toAmount(value), currency };
  };
  return {
    speciality_id: form.speciality_id || null,
    study_year: form.study_year ? Number(form.study_year) : null,
    student_category: form.student_category,
    academic_year: form.academic_year.trim(),
    registration_fee: money(form.registration),
    ...(form.tuition_mode === "month"
      ? { tuition_per_month: { ...money(form.tuition_month), months: Number(form.months) } }
      : { tuition_fee: money(form.tuition_year) }),
    other_fees: form.other.trim() ? money(form.other) : null,
    other_fees_label_fr: form.other_label.trim() || null,
    notes_fr: form.notes.trim() || null,
    valid_from: form.valid_from || null,
    valid_to: form.valid_to || null,
  };
}

const API_FIELDS: Record<string, keyof FeeForm> = {
  registration_fee: "registration",
  tuition_fee: "tuition_year",
  tuition_per_month: "tuition_month",
  other_fees: "other",
  other_fees_label_fr: "other_label",
  notes_fr: "notes",
};

/** Erreurs 422 → champs ; `unplaced` : ce qui ne correspond à aucun champ du formulaire. */
export function feeApiErrors(issues: ValidationIssue[]): { fields: FeeErrors; unplaced: string[] } {
  const fields: FeeErrors = {};
  const unplaced: string[] = [];
  for (const { field, issue } of issues) {
    const name = field.split(".")[0];
    const key = API_FIELDS[name] ?? (name in EMPTY_FEE ? (name as keyof FeeForm) : undefined);
    if (key) fields[key] ??= `Valeur refusée par le serveur (${issue}).`;
    else unplaced.push(issue);
  }
  return { fields, unplaced };
}

/** Même grille : formation, spécialité, année d'études, catégorie et année universitaire. */
export function sameFeeKey(a: FeeSchedule, b: FeeSchedule): boolean {
  return (
    a.programme_id === b.programme_id &&
    a.speciality_id === b.speciality_id &&
    a.study_year === b.study_year &&
    a.student_category === b.student_category &&
    a.academic_year === b.academic_year
  );
}

/** Explique un refus de publication : champs manquants et échéances qui ne tombent pas juste. */
export function publishProblems(details: unknown): string[] {
  if (!Array.isArray(details)) return [];
  return details.map((d: { field?: string; issue?: string; expected?: unknown; actual?: unknown }) => {
    const plan = /^payment_plans\.(.+)\.installments$/.exec(d.field ?? "")?.[1];
    if (plan && d.issue === "sum_mismatch") {
      return `Plan ${plan} : les échéances font ${d.actual}, il faut ${d.expected}. Corriger les montants ou retirer le plan.`;
    }
    if (plan) return `Plan ${plan} : ${d.actual} échéance(s) saisie(s) sur ${d.expected}.`;
    if (d.field === "valid_from") return "Remplir la date « Valable à partir du ».";
    return `${d.field ?? "Champ"} : ${d.issue ?? "refusé"}`;
  });
}

export const canEditFees = (roles: readonly string[]): boolean =>
  roles.some((r) => r === "iit_academic_lead" || r === "isb_academic_lead" || r === "direction");

export const canReadFees = (roles: readonly string[]): boolean => canEditFees(roles) || roles.includes("platform_admin");

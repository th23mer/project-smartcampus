/**
 * Formulaire du profil candidat : conversions et validations, sans React ni réseau.
 *
 * profil de l'API → `fromProfile` → formulaire (textes saisis) → `toBody` → corps du `PUT`.
 * Seuls les relevés **déclarés** entrent dans le formulaire ; ceux qui sont vérifiés par l'équipe
 * ou extraits d'un document sont affichés à part (`officialRecords`) et jamais renvoyés.
 */
import type {
  AcademicRecord,
  CandidateProfile,
  CandidateProfileBody,
} from "@/lib/api/candidate-profile";
import {
  BAC_SUBJECT_LABELS,
  OBTAINED_DIPLOMA_LABELS,
  type BacSection,
  type BacSubjectKey,
  type CandidateType,
  type HigherDiplomaKind,
  type ObtainedDiploma,
} from "@/lib/api/profile-options";
import type { ValidationIssue } from "@/lib/api/types";

// Limites du backend (app/schemas/candidate_profile.py).
export const YEAR_MIN = 1990;
export const YEAR_MAX = 2100;
export const CITY_MAX = 120;
export const GOALS_MAX = 2000;
export const INTERESTS_MAX = 20;
export const UNIVERSITY_YEARS_MAX = 10;
export const LABEL_MAX = 200;

export interface SubjectRow {
  key: BacSubjectKey | "";
  grade: string;
}

export interface UniversityYearRow {
  year: string;
  institution_name: string;
  diploma_label: string;
  average: string;
}

/** Tout est en texte, comme saisi ; "" = non renseigné. */
export interface ProfileForm {
  candidate_type: CandidateType | "";
  birth_date: string;
  city: string;
  bac: { section: BacSection | ""; year: string; average: string; subjects: SubjectRow[] };
  university_years: UniversityYearRow[];
  /** `diploma` : "" = non renseigné, "none" = « aucun » (une vraie réponse). */
  higher_diploma: { diploma: HigherDiplomaKind | ""; label: string; year: string };
  interests: string[];
  /** Intérêt tapé mais pas encore ajouté à la liste : envoyé aussi. */
  interest_draft: string;
  goals: string;
}

/** Erreurs par champ ; clés au format de l'API (`bac.year`, `university_years.0.average`…). */
export type FieldErrors = Record<string, string>;

export const EMPTY_FORM: ProfileForm = {
  candidate_type: "",
  birth_date: "",
  city: "",
  bac: { section: "", year: "", average: "", subjects: [] },
  university_years: [],
  higher_diploma: { diploma: "", label: "", year: "" },
  interests: [],
  interest_draft: "",
  goals: "",
};

/** « 14.5 » → « 14,5 ». */
export function displayGrade(value: string | null): string {
  return (value ?? "").replace(".", ",");
}

// --- Profil → formulaire ---------------------------------------------------------------------------

/** Relevés qui ne viennent pas du candidat : lecture seule. */
export function officialRecords(
  profile: CandidateProfile | null,
  type: AcademicRecord["record_type"],
): AcademicRecord[] {
  return (profile?.academic_records ?? []).filter((r) => r.record_type === type && r.source !== "declared");
}

/**
 * Diplôme **déclaré**. `profile.higher_diploma` est le plus élevé du dossier et peut venir d'un
 * relevé vérifié : il ne sert ici qu'à reconnaître la réponse « aucun ».
 */
function declaredDiploma(profile: CandidateProfile): ProfileForm["higher_diploma"] {
  const record = profile.academic_records.find((r) => r.record_type === "other_diploma" && r.source === "declared");
  if (!record) {
    return { diploma: profile.higher_diploma?.diploma === "none" ? "none" : "", label: "", year: "" };
  }
  const full = record.diploma_label ?? "";
  for (const [kind, name] of Object.entries(OBTAINED_DIPLOMA_LABELS) as [ObtainedDiploma, string][]) {
    const prefix = `${name} : `;
    if (full.startsWith(prefix)) {
      return { diploma: kind, label: full.slice(prefix.length), year: String(record.year) };
    }
  }
  // Intitulé sans type reconnu : gardé en entier, à vérifier par le candidat.
  return { diploma: "other_higher_education", label: full, year: String(record.year) };
}

export function fromProfile(profile: CandidateProfile | null): ProfileForm {
  if (!profile) return EMPTY_FORM;
  const declared = profile.academic_records.filter((r) => r.source === "declared");
  const bac = declared.find((r) => r.record_type === "bac");
  return {
    candidate_type: profile.candidate_type,
    birth_date: profile.birth_date ?? "",
    city: profile.city ?? "",
    bac: bac
      ? {
          section: (bac.bac_section ?? "") as BacSection | "",
          year: String(bac.year),
          average: displayGrade(bac.overall_average),
          subjects: Object.entries(bac.subject_grades).map(([key, grade]) => ({
            key: key as BacSubjectKey,
            grade: displayGrade(grade),
          })),
        }
      : EMPTY_FORM.bac,
    university_years: declared
      .filter((r) => r.record_type === "university_year")
      .map((r) => ({
        year: String(r.year),
        institution_name: r.institution_name ?? "",
        diploma_label: r.diploma_label ?? "",
        average: displayGrade(r.overall_average),
      })),
    higher_diploma: declaredDiploma(profile),
    interests: [...profile.interests],
    interest_draft: "",
    goals: profile.goals ?? "",
  };
}

// --- Formulaire → corps du PUT ---------------------------------------------------------------------

const clean = (value: string): string | null => value.trim() || null;

/** « 14,5 » ou « 14.5 » → « 14.5 » ; vide → null. Suppose la note déjà validée. */
export function gradeToApi(value: string): string | null {
  return clean(value)?.replace(",", ".") ?? null;
}

/** Le bac est déclaré dès qu'un de ses champs est rempli. */
export function hasBac({ bac }: ProfileForm): boolean {
  return Boolean(bac.section || bac.year.trim() || bac.average.trim() || bac.subjects.length);
}

/** Ajoute un intérêt, sans doublon ni valeur vide. */
export function addInterest(interests: string[], value: string): string[] {
  const text = value.trim();
  if (!text || interests.some((i) => i.toLowerCase() === text.toLowerCase())) return interests;
  return [...interests, text];
}

/** Corps complet du `PUT`. Appeler `validateForm` avant : le type et les années doivent être valides. */
export function toBody(form: ProfileForm): CandidateProfileBody {
  const { bac, higher_diploma: diploma } = form;
  const obtained = diploma.diploma !== "" && diploma.diploma !== "none";
  return {
    candidate_type: form.candidate_type as CandidateType,
    birth_date: form.birth_date || null,
    city: clean(form.city),
    goals: clean(form.goals),
    interests: addInterest(form.interests, form.interest_draft),
    bac: hasBac(form)
      ? {
          section: bac.section as BacSection,
          year: Number(bac.year),
          average: gradeToApi(bac.average),
          subject_grades: Object.fromEntries(bac.subjects.map((s) => [s.key, gradeToApi(s.grade)])),
        }
      : null,
    university_years: form.university_years.map((y) => ({
      year: Number(y.year),
      institution_name: y.institution_name.trim(),
      diploma_label: clean(y.diploma_label),
      average: gradeToApi(y.average),
    })),
    higher_diploma:
      diploma.diploma === ""
        ? null
        : {
            diploma: diploma.diploma,
            label: obtained ? clean(diploma.label) : null,
            year: obtained ? Number(diploma.year) : null,
          },
  };
}

/** Deux formulaires ont-ils le même contenu ? */
export function sameForm(a: ProfileForm, b: ProfileForm): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

// --- Validation --------------------------------------------------------------------------------------

export function gradeError(value: string): string | null {
  const text = value.trim();
  if (!text) return null;
  if (!/^-?\d+([.,]\d+)?$/.test(text)) return "Écris un nombre entre 0 et 20, avec une virgule ou un point.";
  const number = Number(text.replace(",", "."));
  if (number < 0 || number > 20) return "La note doit être entre 0 et 20.";
  if (/[.,]\d{3,}$/.test(text)) return "Deux chiffres après la virgule au plus.";
  return null;
}

export function yearError(value: string): string | null {
  const text = value.trim();
  if (!text) return "Indique l'année.";
  if (!/^\d{4}$/.test(text)) return "Écris l'année avec quatre chiffres.";
  const year = Number(text);
  return year < YEAR_MIN || year > YEAR_MAX ? `L'année doit être entre ${YEAR_MIN} et ${YEAR_MAX}.` : null;
}

/** Date du jour du navigateur, au format AAAA-MM-JJ. */
export function localToday(now: Date = new Date()): string {
  const two = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
}

export function validateForm(form: ProfileForm, today: string = localToday()): FieldErrors {
  const errors: FieldErrors = {};
  const set = (key: string, message: string | null) => {
    if (message) errors[key] = message;
  };

  if (!form.candidate_type) set("candidate_type", "Choisis ta situation.");
  if (form.birth_date && form.birth_date > today) set("birth_date", "La date de naissance ne peut pas être dans le futur.");

  if (hasBac(form)) {
    if (!form.bac.section) set("bac.section", "Choisis la série du bac.");
    set("bac.year", yearError(form.bac.year));
    set("bac.average", gradeError(form.bac.average));
    form.bac.subjects.forEach((s, i) => {
      const at = `bac.subject_grades.${i}`;
      if (!s.key) set(`${at}.key`, "Choisis la matière, ou retire la ligne.");
      else if (form.bac.subjects.findIndex((other) => other.key === s.key) < i) {
        set(`${at}.key`, "Cette matière est déjà dans la liste.");
      }
      set(`${at}.grade`, s.grade.trim() ? gradeError(s.grade) : "Indique la note, ou retire la ligne.");
    });
  }

  form.university_years.forEach((y, i) => {
    const at = `university_years.${i}`;
    set(`${at}.year`, yearError(y.year));
    if (!y.institution_name.trim()) set(`${at}.institution_name`, "Indique l'établissement, ou retire l'année.");
    set(`${at}.average`, gradeError(y.average));
  });

  const { diploma, label, year } = form.higher_diploma;
  if (diploma && diploma !== "none") {
    if (!label.trim()) set("higher_diploma.label", "Indique l'intitulé du diplôme.");
    set("higher_diploma.year", yearError(year));
  }

  if (addInterest(form.interests, form.interest_draft).length > INTERESTS_MAX) {
    set("interests", `${INTERESTS_MAX} centres d'intérêt au plus.`);
  }
  return errors;
}

// --- Erreurs 422 de l'API -----------------------------------------------------------------------------

const SIMPLE_FIELDS = new Set([
  "candidate_type",
  "birth_date",
  "city",
  "goals",
  "interests",
  "bac.section",
  "bac.year",
  "bac.average",
  "higher_diploma.diploma",
  "higher_diploma.label",
  "higher_diploma.year",
]);

/** Champ du formulaire visé par un champ de l'API, ou `null` s'il n'a pas d'équivalent. */
function formField(apiField: string, form: ProfileForm): string | null {
  if (SIMPLE_FIELDS.has(apiField)) return apiField;
  const parts = apiField.split(".");
  if (parts[0] === "interests") return "interests";
  if (apiField === "bac") return "bac.section";
  if (apiField === "higher_diploma") return "higher_diploma.diploma";
  if (parts[0] === "bac" && parts[1] === "subject_grades" && parts[2]) {
    const row = form.bac.subjects.findIndex((s) => s.key === parts[2]);
    return row < 0 ? null : `bac.subject_grades.${row}.${parts[3] === "[key]" ? "key" : "grade"}`;
  }
  if (parts[0] === "university_years" && form.university_years[Number(parts[1])]) {
    const known = ["year", "institution_name", "diploma_label", "average"].includes(parts[2]);
    return known ? apiField : `university_years.${parts[1]}.year`;
  }
  return null;
}

const ISSUE_TEXTS: Record<string, string> = {
  required: "Ce champ est obligatoire.",
  string_too_short: "Ce champ est obligatoire.",
  string_too_long: "Ce texte est trop long.",
  too_long: "Il y a trop d'éléments.",
  greater_than_equal: "Cette valeur est trop petite.",
  less_than_equal: "Cette valeur est trop grande.",
  decimal_max_places: "Deux chiffres après la virgule au plus.",
  decimal_parsing: "Écris un nombre.",
  int_parsing: "Écris un nombre entier.",
};

/** Répartit les erreurs 422 : celles d'un champ du formulaire, et le nombre des autres. */
export function apiFieldErrors(
  issues: ValidationIssue[],
  form: ProfileForm,
): { fields: FieldErrors; unplaced: number } {
  const fields: FieldErrors = {};
  let unplaced = 0;
  for (const { field, issue } of issues) {
    const key = field ? formField(field, form) : null;
    if (key) fields[key] ??= ISSUE_TEXTS[issue] ?? "Le serveur a refusé cette valeur : vérifie-la.";
    else unplaced += 1;
  }
  return { fields, unplaced };
}

/** Libellé d'une matière ; un relevé officiel peut en contenir une hors liste. */
export function subjectLabel(key: string): string {
  return (BAC_SUBJECT_LABELS as Record<string, string>)[key] ?? key;
}

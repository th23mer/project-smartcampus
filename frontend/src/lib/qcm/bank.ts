/**
 * Banque de questions, sans React : droits affichés, contrôles de saisie, filtres et compteurs.
 * Les règles sont celles du backend (`app/schemas/qcm.py`), qui les vérifie de nouveau.
 */
import type { BankProgramme, Criterion, QcmQuestion, QuestionBody, QuestionType } from "@/lib/api/qcm-bank";

export const QUESTION_STATUS_LABELS = { draft: "À relire", validated: "Validée", retired: "Retirée" } as const;
export const TYPE_LABELS: Record<QuestionType, string> = { choice: "Choix unique", open: "Réponse libre" };
export const DIFFICULTY_LABELS = ["Très facile", "Facile", "Moyenne", "Difficile", "Très difficile"] as const;
export const OPTION_KEYS = ["A", "B", "C", "D", "E", "F"] as const;

const KEY_PATTERN = /^[a-z][a-z0-9_]{1,39}$/;

/** Minuscules, sans accents. */
const fold = (text: string) => text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

// --- Droits (affichage seulement : le backend décide) ---------------------------------------------

export interface BankRights {
  read: boolean;
  /** Créer et corriger une question de la portée affichée. */
  write: boolean;
  /** Valider, retirer, définir les critères : décision humaine d'un responsable. */
  decide: boolean;
}

export function bankRights(roles: readonly string[], common: boolean): BankRights {
  const lead = roles.includes("iit_academic_lead") || roles.includes("isb_academic_lead");
  const interviews = roles.includes("interview_lead");
  const admin = roles.includes("platform_admin");
  const scoped = lead && !common;
  return { read: lead || interviews || admin, write: scoped || interviews || admin, decide: scoped || interviews };
}

/** Un responsable académique ne voit que les formations de son établissement. */
export function visibleProgrammes(all: BankProgramme[], roles: readonly string[]): BankProgramme[] {
  if (roles.includes("interview_lead") || roles.includes("platform_admin")) return all;
  const codes = [roles.includes("iit_academic_lead") && "IIT", roles.includes("isb_academic_lead") && "ISB"];
  return all.filter((p) => codes.includes(p.institution));
}

// --- Formulaire d'une question --------------------------------------------------------------------

export interface QuestionForm {
  question_type: QuestionType;
  topic: string;
  criterion_key: string;
  difficulty: number;
  stem: string;
  /** Textes des choix A, B, C… dans l'ordre. */
  options: string[];
  /** Position de la bonne réponse dans `options`. */
  correct: number;
  /** Un élément attendu par ligne (réponse libre). */
  expected: string;
  explanation: string;
}

export const EMPTY_QUESTION: QuestionForm = {
  question_type: "choice",
  topic: "",
  criterion_key: "",
  difficulty: 3,
  stem: "",
  options: ["", ""],
  correct: 0,
  expected: "",
  explanation: "",
};

export function fromQuestion(q: QcmQuestion): QuestionForm {
  return {
    question_type: q.question_type,
    topic: q.topic,
    criterion_key: q.criterion_key ?? "",
    difficulty: q.difficulty,
    stem: q.stem,
    options: q.options.length ? q.options.map((o) => o.text) : ["", ""],
    correct: Math.max(0, q.options.findIndex((o) => q.correct_keys.includes(o.key))),
    expected: q.expected_points.join("\n"),
    explanation: q.explanation ?? "",
  };
}

export type QuestionErrors = Partial<Record<keyof QuestionForm, string>>;

const lines = (text: string) => text.split("\n").map((l) => l.trim()).filter(Boolean);

export function validateQuestionForm(form: QuestionForm): QuestionErrors {
  const errors: QuestionErrors = {};
  if (form.topic.trim().length < 2) errors.topic = "Indiquer le thème (2 caractères au moins).";
  if (!KEY_PATTERN.test(form.criterion_key)) errors.criterion_key = "Choisir un critère.";
  if (form.stem.trim().length < 5) errors.stem = "Écrire l'énoncé (5 caractères au moins).";
  if (form.question_type === "open") {
    const points = lines(form.expected);
    if (points.length === 0) errors.expected = "Donner au moins un élément attendu.";
    else if (points.length > 10) errors.expected = "10 éléments au plus.";
    else if (points.some((p) => p.length > 500)) errors.expected = "500 caractères au plus par élément.";
    return errors;
  }
  const texts = form.options.map((o) => o.trim());
  if (texts.length < 2 || texts.some((t) => !t)) {
    errors.options = "Remplir chaque choix, ou retirer ceux en trop (2 au moins).";
  } else if (new Set(texts.map((t) => t.toLowerCase())).size !== texts.length) {
    errors.options = "Deux choix ont le même texte.";
  }
  return errors;
}

export function toQuestionBody(form: QuestionForm): QuestionBody {
  const open = form.question_type === "open";
  return {
    question_type: form.question_type,
    topic: form.topic.trim(),
    criterion_key: form.criterion_key,
    difficulty: form.difficulty,
    stem: form.stem.trim(),
    options: open ? [] : form.options.map((text, i) => ({ key: OPTION_KEYS[i], text: text.trim() })),
    correct_keys: open ? [] : [OPTION_KEYS[form.correct]],
    expected_points: open ? lines(form.expected) : [],
    explanation: form.explanation.trim() || null,
  };
}

// --- Critères -------------------------------------------------------------------------------------

export const totalWeight = (items: Criterion[]): number => items.reduce((sum, c) => sum + c.weight_percent, 0);

/** « Bases scolaires » → `bases_scolaires`. */
export function criterionKey(label: string): string {
  return fold(label)
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^[^a-z]+|_+$/g, "")
    .slice(0, 40);
}

export function criteriaProblem(items: Criterion[]): string | null {
  if (items.length === 0) return "Ajouter au moins un critère.";
  if (items.length > 10) return "10 critères au plus.";
  if (items.some((c) => c.label_fr.trim().length < 2)) return "Donner un nom à chaque critère.";
  if (items.some((c) => !KEY_PATTERN.test(c.key))) return "Un nom de critère doit contenir au moins deux lettres.";
  if (new Set(items.map((c) => c.key)).size !== items.length) return "Deux critères ont le même nom.";
  if (items.some((c) => !Number.isInteger(c.weight_percent) || c.weight_percent < 1)) return "Chaque poids vaut au moins 1 %.";
  const total = totalWeight(items);
  return total === 100 ? null : `Le total doit être 100 % (actuellement ${total} %).`;
}

/** Critères utilisés par des questions (non retirées) mais absents de la liste : elles sont inutilisables. */
export function undefinedCriteria(questions: QcmQuestion[], items: Criterion[]): string[] {
  const defined = new Set(items.map((c) => c.key));
  const used = questions.flatMap((q) => (q.status !== "retired" && q.criterion_key ? [q.criterion_key] : []));
  return [...new Set(used)].filter((key) => !defined.has(key)).sort();
}

// --- Compteurs et filtres -------------------------------------------------------------------------

export function countByStatus(questions: QcmQuestion[]): Record<QcmQuestion["status"], number> {
  const counts = { draft: 0, validated: 0, retired: 0 };
  for (const q of questions) counts[q.status] += 1;
  return counts;
}

export interface BankFilter {
  status: QcmQuestion["status"] | "all";
  type: QuestionType | "";
  difficulty: string;
  search: string;
}

export function filterQuestions(questions: QcmQuestion[], f: BankFilter): QcmQuestion[] {
  const words = fold(f.search).split(/\s+/).filter(Boolean);
  return questions.filter(
    (q) =>
      (f.status === "all" || q.status === f.status) &&
      (!f.type || q.question_type === f.type) &&
      (!f.difficulty || q.difficulty === Number(f.difficulty)) &&
      words.every((w) => fold(`${q.stem} ${q.topic}`).includes(w)),
  );
}

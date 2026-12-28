import { describe, expect, it } from "vitest";
import type { Criterion, QcmQuestion } from "@/lib/api/qcm-bank";
import {
  bankRights,
  criteriaProblem,
  criterionKey,
  EMPTY_QUESTION,
  filterQuestions,
  fromQuestion,
  toQuestionBody,
  undefinedCriteria,
  validateQuestionForm,
  visibleProgrammes,
} from "../bank";

const question = (over: Partial<QcmQuestion> = {}): QcmQuestion => ({
  id: "q1",
  programme_id: "p1",
  programme_code: "LIC-INFO",
  speciality_id: null,
  question_type: "choice",
  topic: "suites",
  criterion_key: "logique",
  difficulty: 1,
  stem: "Quel nombre complète la suite ?",
  options: [
    { key: "A", text: "30" },
    { key: "B", text: "48" },
  ],
  correct_keys: ["B"],
  expected_points: [],
  explanation: null,
  origin: "staff",
  generator_model: null,
  status: "draft",
  validated_at: null,
  ...over,
});
const criterion = (key: string, weight_percent: number): Criterion => ({ key, label_fr: key, description_fr: null, weight_percent });

describe("droits affichés", () => {
  it("le responsable académique ne modifie pas les questions communes", () => {
    expect(bankRights(["iit_academic_lead"], false)).toEqual({ read: true, write: true, decide: true });
    expect(bankRights(["iit_academic_lead"], true)).toEqual({ read: true, write: false, decide: false });
  });
  it("l'administrateur écrit mais ne valide pas ; la direction n'a pas accès", () => {
    expect(bankRights(["platform_admin"], false)).toEqual({ read: true, write: true, decide: false });
    expect(bankRights(["direction"], false).read).toBe(false);
  });
  it("chaque responsable voit son établissement", () => {
    const all = ["IIT", "ISB"].map((institution) => ({ id: institution, code: institution, name: institution, institution }));
    expect(visibleProgrammes(all, ["isb_academic_lead"]).map((p) => p.id)).toEqual(["ISB"]);
    expect(visibleProgrammes(all, ["interview_lead"])).toHaveLength(2);
  });
});

describe("formulaire d'une question", () => {
  it("relit une question à l'identique", () => {
    const body = toQuestionBody(fromQuestion(question()));
    expect(body.options).toEqual(question().options);
    expect(body.correct_keys).toEqual(["B"]);
  });
  it("signale les champs vides et les choix en double", () => {
    expect(Object.keys(validateQuestionForm(EMPTY_QUESTION)).sort()).toEqual(["criterion_key", "options", "stem", "topic"]);
    const form = { ...fromQuestion(question()), options: ["Oui", "oui "] };
    expect(validateQuestionForm(form).options).toMatch(/même texte/);
  });
  it("une question libre n'envoie ni choix ni bonne réponse", () => {
    const form = { ...fromQuestion(question()), question_type: "open" as const, expected: "un exemple\n\n un but " };
    expect(validateQuestionForm(form)).toEqual({});
    expect(toQuestionBody(form)).toMatchObject({ options: [], correct_keys: [], expected_points: ["un exemple", "un but"] });
  });
});

describe("critères", () => {
  it("exige un total de 100 %", () => {
    expect(criteriaProblem([criterion("logique", 40), criterion("bases", 60)])).toBeNull();
    expect(criteriaProblem([criterion("logique", 40), criterion("bases", 50)])).toMatch(/90 %/);
    expect(criteriaProblem([criterion("logique", 50), criterion("logique", 50)])).toMatch(/même nom/);
  });
  it("fabrique une clé acceptée par le serveur", () => {
    expect(criterionKey("Bases scolaires (été)")).toBe("bases_scolaires_ete");
    expect(criterionKey("2e langue")).toBe("e_langue");
  });
  it("liste les critères utilisés mais non définis, hors questions retirées", () => {
    const rows = [question(), question({ criterion_key: "bases" }), question({ criterion_key: "vieux", status: "retired" })];
    expect(undefinedCriteria(rows, [criterion("logique", 100)])).toEqual(["bases"]);
  });
});

it("filtre par état et par texte, sans tenir compte des accents", () => {
  const rows = [question(), question({ id: "q2", status: "validated", stem: "Résoudre l'équation" })];
  const base = { status: "all" as const, type: "" as const, difficulty: "", search: "" };
  expect(filterQuestions(rows, { ...base, search: "resoudre" }).map((q) => q.id)).toEqual(["q2"]);
  expect(filterQuestions(rows, { ...base, status: "draft" }).map((q) => q.id)).toEqual(["q1"]);
});

import { describe, expect, it } from "vitest";
import type { AcademicRecord, CandidateProfile } from "@/lib/api/candidate-profile";
import { dropDraft, hasDraft, keepDraft, readDraft } from "../draft";
import {
  EMPTY_FORM,
  addInterest,
  apiFieldErrors,
  fromProfile,
  gradeError,
  localToday,
  officialRecords,
  sameForm,
  toBody,
  validateForm,
  yearError,
  type ProfileForm,
} from "../form";

const record = (over: Partial<AcademicRecord>): AcademicRecord => ({
  id: "r",
  record_type: "bac",
  bac_section: null,
  year: 2024,
  institution_name: null,
  diploma_label: null,
  overall_average: null,
  subject_grades: {},
  source: "declared",
  ...over,
});

const DECLARED: AcademicRecord[] = [
  record({
    id: "bac",
    bac_section: "mathematiques",
    year: 2022,
    diploma_label: "Baccalauréat",
    overall_average: "14.5",
    subject_grades: { mathematiques: "15.25", langue_option: "0" },
  }),
  record({
    id: "uy",
    record_type: "university_year",
    year: 2023,
    institution_name: "Faculté de test",
    diploma_label: "Licence de test",
    overall_average: "11",
  }),
  record({ id: "uy2", record_type: "university_year", year: 2024, institution_name: "Institut de test" }),
  record({ id: "dip", record_type: "other_diploma", year: 2025, diploma_label: "Licence : Licence : mention test" }),
];

const profile = (over: Partial<CandidateProfile> = {}): CandidateProfile => ({
  id: "p",
  user_id: "u",
  candidate_type: "transfer",
  birth_date: "2004-04-12",
  city: "Sfax",
  goals: "Devenir ingénieure\nen informatique",
  interests: ["IA, données", "réseaux"],
  profile_status: "confirmed",
  confirmed_at: "2026-12-19T10:00:00Z",
  academic_records: DECLARED,
  higher_diploma: { diploma: "licence", label: "Licence : mention test", year: 2025 },
  updated_at: "2026-12-19T10:00:00Z",
  ...over,
});

const form = (over: Partial<ProfileForm> = {}): ProfileForm => ({ ...EMPTY_FORM, candidate_type: "new_bachelor", ...over });

describe("aller-retour profil → formulaire → PUT", () => {
  it("renvoie tout ce qui est déclaré, sans perte", () => {
    const loaded = fromProfile(profile());
    expect(validateForm(loaded)).toEqual({});
    expect(toBody(loaded)).toEqual({
      candidate_type: "transfer",
      birth_date: "2004-04-12",
      city: "Sfax",
      goals: "Devenir ingénieure\nen informatique",
      interests: ["IA, données", "réseaux"],
      bac: {
        section: "mathematiques",
        year: 2022,
        average: "14.5",
        subject_grades: { mathematiques: "15.25", langue_option: "0" },
      },
      university_years: [
        { year: 2023, institution_name: "Faculté de test", diploma_label: "Licence de test", average: "11" },
        { year: 2024, institution_name: "Institut de test", diploma_label: null, average: null },
      ],
      higher_diploma: { diploma: "licence", label: "Licence : mention test", year: 2025 },
    });
  });

  it("notes affichées avec une virgule", () => {
    expect(fromProfile(profile()).bac.average).toBe("14,5");
  });

  it("sans profil : formulaire vide, rien n'est pré-rempli", () => {
    expect(fromProfile(null)).toEqual(EMPTY_FORM);
    expect(toBody(form())).toEqual({
      candidate_type: "new_bachelor",
      birth_date: null,
      city: null,
      goals: null,
      interests: [],
      bac: null,
      university_years: [],
      higher_diploma: null,
    });
  });
});

describe("diplôme du supérieur", () => {
  const bare = { academic_records: [] as AcademicRecord[] };

  it("« aucun » et « non renseigné » restent distincts", () => {
    const none = fromProfile(profile({ ...bare, higher_diploma: { diploma: "none", label: null, year: null } }));
    const unknown = fromProfile(profile({ ...bare, higher_diploma: null }));
    expect(none.higher_diploma.diploma).toBe("none");
    expect(unknown.higher_diploma.diploma).toBe("");
    expect(toBody(none).higher_diploma).toEqual({ diploma: "none", label: null, year: null });
    expect(toBody(unknown).higher_diploma).toBeNull();
  });

  it("intitulé et année obligatoires, sauf pour « aucun »", () => {
    const errorsOf = (diploma: ProfileForm["higher_diploma"]["diploma"]) =>
      Object.keys(validateForm(form({ higher_diploma: { diploma, label: " ", year: "" } })));
    expect(errorsOf("licence")).toEqual(["higher_diploma.label", "higher_diploma.year"]);
    expect(errorsOf("none")).toEqual([]);
    expect(errorsOf("")).toEqual([]);
  });

  it("« aucun » n'envoie pas l'intitulé tapé avant", () => {
    const body = toBody(form({ higher_diploma: { diploma: "none", label: "Licence", year: "2025" } }));
    expect(body.higher_diploma).toEqual({ diploma: "none", label: null, year: null });
  });
});

describe("relevés vérifiés ou extraits", () => {
  const official = [
    record({ id: "v1", bac_section: "lettres", year: 2021, overall_average: "12", source: "staff_verified" }),
    record({ id: "v2", record_type: "university_year", institution_name: "X", source: "extracted_from_document" }),
    record({ id: "v3", record_type: "other_diploma", diploma_label: "Licence en droit", source: "staff_verified" }),
  ];

  it("ne sont jamais renvoyés comme déclarés, même le diplôme le plus élevé", () => {
    const p = profile({
      academic_records: official,
      higher_diploma: { diploma: "licence", label: "Licence en droit", year: 2024 },
    });
    expect(toBody(fromProfile(p))).toMatchObject({ bac: null, university_years: [], higher_diploma: null });
    expect(officialRecords(p, "other_diploma").map((r) => r.id)).toEqual(["v3"]);
  });

  it("n'écrasent pas ce que le candidat a déclaré", () => {
    const p = profile({
      academic_records: [
        ...official,
        record({ record_type: "other_diploma", year: 2023, diploma_label: "Cycle préparatoire : MP" }),
      ],
      higher_diploma: { diploma: "licence", label: "Licence en droit", year: 2024 },
    });
    expect(toBody(fromProfile(p)).higher_diploma).toEqual({ diploma: "preparatory_cycle", label: "MP", year: 2023 });
  });
});

describe("notes, années et dates", () => {
  it.each(["14,5", "14.5", " 14,50 ", "0", "20", "20,00", ""])("accepte %j", (v) => {
    expect(gradeError(v)).toBeNull();
  });

  it.each([
    ["20,01", /entre 0 et 20/],
    ["-1", /entre 0 et 20/],
    ["14,555", /Deux chiffres/],
    ["14,", /nombre/],
    ["quatorze", /nombre/],
    ["1e1", /nombre/],
  ])("refuse %j", (v, message) => {
    expect(gradeError(v)).toMatch(message);
  });

  it("virgule ou point : même valeur envoyée", () => {
    for (const average of ["14,5", "14.5", " 14,5 "]) {
      const f = form({ bac: { section: "sport", year: "2025", average, subjects: [{ key: "arabe", grade: "9,75" }] } });
      expect(toBody(f).bac).toEqual({ section: "sport", year: 2025, average: "14.5", subject_grades: { arabe: "9.75" } });
    }
  });

  it("année sur quatre chiffres, dans les limites du backend", () => {
    expect(yearError("2025")).toBeNull();
    for (const bad of ["", "25", "1989", "2101", "2025,5"]) expect(yearError(bad)).toMatch(/année/);
  });

  it("date de naissance pas dans le futur", () => {
    expect(validateForm(form({ birth_date: "2026-12-20" }), "2026-12-19")).toHaveProperty("birth_date");
    expect(validateForm(form({ birth_date: "2026-12-19" }), "2026-12-19")).toEqual({});
    expect(localToday(new Date(2026, 0, 5))).toBe("2026-01-05");
  });
});

describe("validation", () => {
  it("situation obligatoire ; bac facultatif mais complet dès qu'il est commencé", () => {
    expect(Object.keys(validateForm(EMPTY_FORM))).toEqual(["candidate_type"]);
    const started = form({ bac: { section: "", year: "", average: "12", subjects: [{ key: "", grade: "" }] } });
    expect(Object.keys(validateForm(started))).toEqual([
      "bac.section",
      "bac.year",
      "bac.subject_grades.0.key",
      "bac.subject_grades.0.grade",
    ]);
  });

  it("une matière ne peut pas être saisie deux fois", () => {
    const subjects = [{ key: "arabe" as const, grade: "10" }, { key: "arabe" as const, grade: "12" }];
    const errors = validateForm(form({ bac: { section: "lettres", year: "2025", average: "", subjects } }));
    expect(Object.keys(errors)).toEqual(["bac.subject_grades.1.key"]);
  });

  it("une année d'études vide est signalée, pas effacée", () => {
    const row = { year: "", institution_name: "", diploma_label: "", average: "" };
    expect(Object.keys(validateForm(form({ university_years: [row] })))).toEqual([
      "university_years.0.year",
      "university_years.0.institution_name",
    ]);
  });

  it("intérêts : sans doublon, texte en attente envoyé, 20 au plus", () => {
    expect(addInterest(["IA"], " ia ")).toEqual(["IA"]);
    expect(toBody(form({ interests: ["IA"], interest_draft: " réseaux " })).interests).toEqual(["IA", "réseaux"]);
    const interests = Array.from({ length: 20 }, (_, i) => `domaine ${i}`);
    expect(validateForm(form({ interests }))).toEqual({});
    expect(validateForm(form({ interests, interest_draft: "un de plus" }))).toHaveProperty("interests");
  });
});

describe("erreurs 422 de l'API", () => {
  it("rattachées au champ du formulaire", () => {
    const f = fromProfile(profile());
    const { fields, unplaced } = apiFieldErrors(
      [
        { field: "bac.average", issue: "less_than_equal" },
        { field: "bac.subject_grades.langue_option", issue: "decimal_max_places" },
        { field: "university_years.1.average", issue: "decimal_parsing" },
        { field: "higher_diploma", issue: "value_error" },
        { field: "champ_inconnu", issue: "extra_forbidden" },
      ],
      f,
    );
    expect(Object.keys(fields)).toEqual([
      "bac.average",
      "bac.subject_grades.1.grade",
      "university_years.1.average",
      "higher_diploma.diploma",
    ]);
    expect(unplaced).toBe(1);
  });
});

describe("saisie gardée en mémoire", () => {
  it("par compte, jusqu'à l'enregistrement", () => {
    const typed = form({ city: "Sfax" });
    keepDraft("u1", typed);
    expect(hasDraft()).toBe(true);
    expect(readDraft("u2")).toBeNull();
    expect(sameForm(readDraft("u1")!, typed)).toBe(true);
    dropDraft("u1");
    expect(hasDraft()).toBe(false);
  });
});

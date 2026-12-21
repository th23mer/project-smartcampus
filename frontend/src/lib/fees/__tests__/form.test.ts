import { describe, expect, it } from "vitest";
import type { FeeSchedule } from "@/lib/api/fees";
import {
  EMPTY_FEE,
  amountToInput,
  canEditFees,
  canReadFees,
  computeTotals,
  feeApiErrors,
  formatMoney,
  fromFee,
  parseAmount,
  publishProblems,
  toAmount,
  toFeeBody,
  validateFee,
  type FeeForm,
} from "../form";

const form = (over: Partial<FeeForm>): FeeForm => ({
  ...EMPTY_FEE,
  programme_id: "p",
  academic_year: "2026-2027",
  registration: "800",
  tuition_year: "6500",
  ...over,
});
const MONTHLY = { tuition_mode: "month", tuition_year: "", tuition_month: "667,5", months: "9" } as const;

describe("montants", () => {
  it.each([
    ["800", 800_000],
    ["1 234,5", 1_234_500],
    ["0,500", 500],
    ["1234.500", 1_234_500],
    ["667,5670", 667_567],
  ])("lit %s", (text, millimes) => expect(parseAmount(text)).toBe(millimes));

  it.each(["1.234", "1,234", "1,234.50", "-5", "667 DT", "", "1,2345", "9999999999"])("refuse %s", (text) =>
    expect(typeof parseAmount(text)).toBe("string"),
  );

  it("réaffiche un montant du serveur sans le changer", () => {
    for (const amount of ["667.500", "667.567", "6500.000", "0.500", "1234.567", "0.000"]) {
      expect(toAmount(parseAmount(amountToInput(amount)) as number)).toBe(amount);
    }
  });

  it("met en forme", () => {
    expect(formatMoney({ amount: "1006007.500", currency: "TND" })).toBe("1 006 007,500 TND");
    expect(formatMoney({ amount: "800.000", currency: "EUR" })).toBe("800,000 EUR");
  });
});

describe("scolarité par an ou par mois", () => {
  it("calcule le total", () => {
    expect(computeTotals(form({ other: "50" }))).toEqual({ tuition: 6_500_000, total: 7_350_000 });
    expect(computeTotals(form(MONTHLY))).toEqual({ tuition: 6_007_500, total: 6_807_500 });
    expect(computeTotals(form({ ...MONTHLY, months: "" }))).toBeNull();
  });

  it("n'envoie que la façon choisie", () => {
    const monthly = toFeeBody(form({ ...MONTHLY, tuition_year: "1" }));
    expect(monthly.tuition_per_month).toEqual({ amount: "667.500", currency: "TND", months: 9 });
    expect(monthly).not.toHaveProperty("tuition_fee");
    const yearly = toFeeBody(form({ tuition_month: "1", months: "2", currency: "eur" }));
    expect(yearly.tuition_fee).toEqual({ amount: "6500.000", currency: "EUR" });
    expect(yearly).not.toHaveProperty("tuition_per_month");
    expect(yearly.registration_fee.currency).toBe("EUR");
  });
});

describe("contrôles", () => {
  it("accepte une grille complète", () => expect(validateFee(form({}))).toEqual({}));

  it("signale chaque champ", () => {
    expect(Object.keys(validateFee(EMPTY_FEE)).sort()).toEqual(
      ["academic_year", "programme_id", "registration", "tuition_year"].sort(),
    );
    expect(validateFee(form({ academic_year: "2026-2028" }))).toHaveProperty("academic_year");
    expect(validateFee(form({ ...MONTHLY, months: "13" }))).toHaveProperty("months");
    expect(validateFee(form({ ...MONTHLY, tuition_month: "0" }))).toHaveProperty("tuition_month");
    expect(validateFee(form({ other: "50" }))).toHaveProperty("other_label");
    expect(validateFee(form({ valid_from: "2026-09-01", valid_to: "2026-09-01" }))).toHaveProperty("valid_to");
  });

  it("replace les erreurs du serveur", () => {
    const { fields, unplaced } = feeApiErrors([
      { field: "registration_fee.amount", issue: "x" },
      { field: "valid_from", issue: "y" },
      { field: "", issue: "règle croisée" },
    ]);
    expect(Object.keys(fields)).toEqual(["registration", "valid_from"]);
    expect(unplaced).toEqual(["règle croisée"]);
  });

  it("explique un refus de publication", () => {
    const [plan, date] = publishProblems([
      { field: "payment_plans.TRANCHES-3.installments", issue: "sum_mismatch", expected: "7800.000", actual: "7300.000" },
      { field: "valid_from", issue: "required" },
    ]);
    expect(plan).toContain("7800.000");
    expect(date).toContain("Valable à partir du");
    expect(publishProblems({ hint: "x" })).toEqual([]);
  });
});

it("relit une grille mensuelle telle que saisie", () => {
  const money = (amount: string) => ({ amount, currency: "TND" });
  const fee: FeeSchedule = {
    id: "f",
    programme_id: "p",
    speciality_id: null,
    study_year: null,
    student_category: "tunisian",
    academic_year: "2026-2027",
    currency: "TND",
    registration_fee: money("800.000"),
    tuition_fee: money("6007.500"),
    tuition_per_month: money("667.500"),
    tuition_months: 9,
    other_fees: money("0.000"),
    other_fees_label_fr: null,
    annual_total: money("6807.500"),
    notes_fr: null,
    payment_plans: [],
    publication_status: "draft",
    valid_from: null,
    valid_to: null,
    etag: "e",
  };
  expect(fromFee(fee)).toMatchObject({ tuition_mode: "month", tuition_month: "667,5", months: "9", tuition_year: "" });
  expect(toFeeBody(fromFee(fee)).tuition_per_month).toEqual({ amount: "667.500", currency: "TND", months: 9 });
});

it("droits d'affichage : l'admin lit sans modifier", () => {
  expect(canEditFees(["direction"])).toBe(true);
  expect(canEditFees(["platform_admin"])).toBe(false);
  expect(canReadFees(["platform_admin"])).toBe(true);
  expect(canReadFees(["interview_lead"])).toBe(false);
});

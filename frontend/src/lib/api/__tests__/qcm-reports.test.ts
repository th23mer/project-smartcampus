import { describe, expect, it } from "vitest";
import { isReady, optionText, type QcmReportSummary, type ReportItem } from "../qcm-reports";

const item = {
  options: [
    { key: "A", text: "30" },
    { key: "B", text: "36" },
  ],
} as ReportItem;

describe("rapports de test", () => {
  it("affiche la réponse choisie, ou un tiret si elle manque", () => {
    expect(optionText(item, ["B"])).toBe("B. 36");
    expect(optionText(item, null)).toBe("—");
    expect(optionText(item, ["Z"])).toBe("—");
  });

  it("n'ouvre que les rapports prêts", () => {
    const states = ["in_preparation", "waiting_for_model", "failed", "to_validate", "validated"] as const;
    const ready = states.filter((state) => isReady({ state } as QcmReportSummary));
    expect(ready).toEqual(["to_validate", "validated"]);
  });
});

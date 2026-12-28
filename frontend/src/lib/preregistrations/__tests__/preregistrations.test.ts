import { describe, expect, it } from "vitest";
import { STATUS_LABELS, type PreregistrationStatus } from "@/lib/api/preregistrations";
import { currentStage, STAGES, statusTone } from "../progress";
import { matches } from "../search";

describe("avancement d'un dossier", () => {
  it("place chaque état dans la frise, sauf les dossiers clos", () => {
    const closed = (Object.keys(STATUS_LABELS) as PreregistrationStatus[]).filter((s) => currentStage(s) === null);
    expect(closed).toEqual(["rejected", "withdrawn", "abandoned"]);
    expect(currentStage("under_review")).toBe(1);
    expect(currentStage("enrolled")).toBe(STAGES.length);
  });

  it("signale ce qui attend le candidat", () => {
    expect(statusTone("incomplete")).toBe("amber");
    expect(statusTone("admitted")).toBe("emerald");
    expect(statusTone("rejected")).toBe("muted");
  });
});

describe("recherche d'une formation", () => {
  it("ignore les accents, la casse et l'ordre des mots", () => {
    expect(matches("Génie Informatique IIT", "iit genie")).toBe(true);
    expect(matches("Génie Civil IIT", "informatique")).toBe(false);
    expect(matches("Génie Civil IIT", " ")).toBe(true);
  });
});

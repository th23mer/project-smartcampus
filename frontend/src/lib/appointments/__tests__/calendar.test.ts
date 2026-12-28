import { describe, expect, it } from "vitest";
import { monthGrid, monthLabel, shiftMonth, slotsByDay } from "../calendar";

describe("calendrier des créneaux", () => {
  it("commence la semaine le lundi", () => {
    // Le 1er janvier 2027 est un vendredi : quatre cases vides avant.
    const grid = monthGrid("2027-01");
    expect(grid.slice(0, 5)).toEqual([null, null, null, null, "2027-01-01"]);
    expect(grid.at(-1)).toBe("2027-01-31");
    expect(monthGrid("2027-02")[0]).toBe("2027-02-01");
    expect(monthGrid("2028-02").at(-1)).toBe("2028-02-29");
  });

  it("change de mois et d'année", () => {
    expect(shiftMonth("2026-12", 1)).toBe("2027-01");
    expect(shiftMonth("2027-01", -1)).toBe("2026-12");
    expect(monthLabel("2027-01")).toBe("janvier 2027");
  });

  it("regroupe par jour de Tunis, dans l'ordre des heures", () => {
    const days = slotsByDay([
      { starts_at: "2027-01-05T10:00:00Z" },
      { starts_at: "2027-01-05T08:00:00Z" },
      // 23 h 30 UTC : déjà le lendemain à Tunis.
      { starts_at: "2027-01-05T23:30:00Z" },
    ]);
    expect([...days.keys()]).toEqual(["2027-01-05", "2027-01-06"]);
    expect(days.get("2027-01-05")?.[0].starts_at).toBe("2027-01-05T08:00:00Z");
  });
});

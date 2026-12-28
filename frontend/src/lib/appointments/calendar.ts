/** Calendrier des créneaux, sans React. Mois « AAAA-MM », jours « AAAA-MM-JJ » (heure de Tunis). */
import { tunisDayKey } from "@/lib/dates/tunis";

export const WEEKDAYS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."] as const;

/** Jours du mois, semaine commençant le lundi ; `null` avant le 1er. */
export function monthGrid(month: string): (string | null)[] {
  const [year, m] = month.split("-").map(Number);
  const offset = (new Date(Date.UTC(year, m - 1, 1)).getUTCDay() + 6) % 7;
  const days = new Date(Date.UTC(year, m, 0)).getUTCDate();
  return [
    ...Array<null>(offset).fill(null),
    ...Array.from({ length: days }, (_, i) => `${month}-${String(i + 1).padStart(2, "0")}`),
  ];
}

export function shiftMonth(month: string, by: number): string {
  const [year, m] = month.split("-").map(Number);
  return new Date(Date.UTC(year, m - 1 + by, 1)).toISOString().slice(0, 7);
}

export function monthLabel(month: string): string {
  return new Date(`${month}-01T12:00:00Z`).toLocaleDateString("fr-FR", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
}

/** Créneaux regroupés par jour, dans l'ordre des heures. */
export function slotsByDay<T extends { starts_at: string }>(slots: T[]): Map<string, T[]> {
  const days = new Map<string, T[]>();
  for (const slot of [...slots].sort((a, b) => Date.parse(a.starts_at) - Date.parse(b.starts_at))) {
    const key = tunisDayKey(slot.starts_at);
    days.set(key, [...(days.get(key) ?? []), slot]);
  }
  return days;
}

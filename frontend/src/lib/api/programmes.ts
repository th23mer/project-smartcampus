/** Formations publiées (catalogue public) : liste, spécialités, années ouvertes et conditions. */
import { api } from "./client";
import { ApiError } from "./errors";
import type { Paginated } from "./types";

export interface ProgrammeSummary {
  id: string;
  code: string;
  name: string;
  institution: string;
  level: string;
  duration_years: number | null;
  speciality_count: number;
}

export interface ProgrammeDetail extends ProgrammeSummary {
  description: string | null;
  specialities: { id: string; name: string }[];
}

export interface AdmissionCondition {
  id: string;
  speciality_id: string | null;
  entry_level: number;
  label: string;
}

export const LEVEL_LABELS: Record<string, string> = {
  licence: "Licence",
  preparatory: "Cycle préparatoire",
  engineering: "Cycle ingénieur",
  master: "Master",
  other: "Autre cursus",
};

export async function listProgrammes(): Promise<ProgrammeSummary[]> {
  const page = await api.get<Paginated<ProgrammeSummary>>("/catalogue/programmes", { query: { page_size: 100 } });
  return page.items;
}

const path = (id: string) => `/catalogue/programmes/${encodeURIComponent(id)}`;

export const getProgramme = (id: string) => api.get<ProgrammeDetail>(path(id));

/** Années dont les conditions sont publiées : l'API les donne quand l'année n'est pas précisée. */
export async function listAcademicYears(programmeId: string): Promise<string[]> {
  try {
    const found = await api.get<{ available_academic_years: string[] }>(`${path(programmeId)}/admission-conditions`);
    return found.available_academic_years;
  } catch (err) {
    if (err instanceof ApiError && err.code === "ACADEMIC_YEAR_REQUIRED" && !Array.isArray(err.details)) {
      const years = err.details?.available_academic_years;
      if (Array.isArray(years)) return years.map(String);
    }
    throw err;
  }
}

export async function listConditions(programmeId: string, academicYear: string): Promise<AdmissionCondition[]> {
  const found = await api.get<{ conditions: AdmissionCondition[] }>(`${path(programmeId)}/admission-conditions`, {
    query: { academic_year: academicYear },
  });
  return found.conditions;
}

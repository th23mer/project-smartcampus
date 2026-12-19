/**
 * Profil candidat déclaré (`GET` et `PUT /candidates/me/profile`).
 * Le `PUT` **remplace** toutes les données déclarées : un champ oublié est effacé.
 */
import { api } from "./client";
import { ApiError } from "./errors";
import type { BacSection, BacSubjectKey, CandidateType, HigherDiplomaKind } from "./profile-options";

export type RecordSource = "declared" | "extracted_from_document" | "staff_verified";

export interface AcademicRecord {
  id: string;
  record_type: "bac" | "university_year" | "other_diploma";
  bac_section: string | null;
  year: number;
  institution_name: string | null;
  diploma_label: string | null;
  /** Moyenne sur 20, en chaîne décimale (« 14.5 »). */
  overall_average: string | null;
  subject_grades: Record<string, string>;
  source: RecordSource;
}

export interface HigherDiploma {
  diploma: HigherDiplomaKind;
  label: string | null;
  year: number | null;
}

export interface CandidateProfile {
  id: string;
  user_id: string;
  candidate_type: CandidateType;
  birth_date: string | null;
  city: string | null;
  goals: string | null;
  interests: string[];
  profile_status: "ai_draft" | "confirmed";
  confirmed_at: string | null;
  academic_records: AcademicRecord[];
  /** Le plus élevé du **dossier** : il peut venir d'un relevé vérifié, pas du candidat. */
  higher_diploma: HigherDiploma | null;
  updated_at: string;
}

/** Corps du `PUT` : données déclarées seulement. */
export interface CandidateProfileBody {
  candidate_type: CandidateType;
  birth_date: string | null;
  city: string | null;
  goals: string | null;
  interests: string[];
  bac: {
    section: BacSection;
    year: number;
    average: string | null;
    subject_grades: Partial<Record<BacSubjectKey, string>>;
  } | null;
  university_years: {
    year: number;
    institution_name: string;
    diploma_label: string | null;
    average: string | null;
  }[];
  higher_diploma: HigherDiploma | null;
}

/** Profil du candidat connecté, ou `null` s'il n'en a pas encore (404 attendu). */
export async function getMyProfile(): Promise<CandidateProfile | null> {
  try {
    return await api.get<CandidateProfile>("/candidates/me/profile");
  } catch (err) {
    if (err instanceof ApiError && err.status === 404 && err.code === "NOT_FOUND") return null;
    throw err;
  }
}

export function saveMyProfile(body: CandidateProfileBody): Promise<CandidateProfile> {
  return api.put<CandidateProfile>("/candidates/me/profile", body);
}

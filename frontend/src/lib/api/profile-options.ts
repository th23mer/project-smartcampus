/**
 * Listes fermées du profil candidat et leurs libellés français.
 *
 * Les clés recopient le backend (`app/models/enums.py`, `app/schemas/candidate_profile.py`,
 * `app/services/candidate_profile.py`) ; `backend/tests/verification/test_listes_du_profil.py`
 * lit ce fichier et échoue si elles divergent. Garder une entrée `clé: "libellé"` par ligne.
 */

export const CANDIDATE_TYPE_LABELS = {
  new_bachelor: "Je prépare ou je viens d'avoir mon bac",
  transfer: "J'ai déjà commencé des études supérieures",
  other: "Autre situation",
} as const;

export const BAC_SECTION_LABELS = {
  mathematiques: "Mathématiques",
  sciences_experimentales: "Sciences expérimentales",
  sciences_techniques: "Sciences techniques",
  sciences_informatique: "Sciences de l'informatique",
  economie_gestion: "Économie et gestion",
  lettres: "Lettres",
  sport: "Sport",
} as const;

export const BAC_SUBJECT_LABELS = {
  mathematiques: "Mathématiques",
  physique: "Physique",
  sciences_vie_terre: "Sciences de la vie et de la Terre",
  informatique: "Informatique",
  algorithmique_programmation: "Algorithmique et programmation",
  sti: "Systèmes et technologies de l'informatique (STI)",
  technologie: "Technologie",
  economie: "Économie",
  gestion: "Gestion",
  histoire_geographie: "Histoire-géographie",
  philosophie: "Philosophie",
  pensee_islamique: "Pensée islamique",
  arabe: "Arabe",
  francais: "Français",
  anglais: "Anglais",
  langue_option: "Langue en option",
  education_physique: "Éducation physique",
  sciences_biologiques: "Sciences biologiques",
} as const;

/** Diplômes obtenus : le backend enregistre ce libellé devant l'intitulé (« Licence : … »). */
export const OBTAINED_DIPLOMA_LABELS = {
  licence: "Licence",
  preparatory_cycle: "Cycle préparatoire",
  other_higher_education: "Autre diplôme du supérieur",
} as const;

export type CandidateType = keyof typeof CANDIDATE_TYPE_LABELS;
export type BacSection = keyof typeof BAC_SECTION_LABELS;
export type BacSubjectKey = keyof typeof BAC_SUBJECT_LABELS;
export type ObtainedDiploma = keyof typeof OBTAINED_DIPLOMA_LABELS;
/** `none` : le candidat a répondu qu'il n'a aucun diplôme du supérieur. */
export type HigherDiplomaKind = ObtainedDiploma | "none";

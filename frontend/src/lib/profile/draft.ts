/**
 * Saisie du profil non enregistrée, gardée **en mémoire** (jamais sur le disque) et par compte.
 * Elle survit à une session expirée ou au bouton « Précédent », pas à la fermeture de l'onglet.
 */
import type { ProfileForm } from "./form";

const drafts = new Map<string, ProfileForm>();

export function keepDraft(userId: string, form: ProfileForm): void {
  drafts.set(userId, form);
}

export function readDraft(userId: string): ProfileForm | null {
  return drafts.get(userId) ?? null;
}

export function dropDraft(userId: string): void {
  drafts.delete(userId);
}

export function hasDraft(): boolean {
  return drafts.size > 0;
}

/**
 * Identité simulée, pour le développement seulement.
 *
 * Le backend (SA-7) accepte les en-têtes `X-Dev-User-Id`, `X-Dev-Roles` et
 * `X-Dev-Institution-Id` seulement si `APP_ENV=dev|test`. Le front ne les envoie que si
 * `NEXT_PUBLIC_APP_ENV=dev`. Un utilisateur réellement connecté (jeton Bearer, E3) passe
 * avant : le client n'envoie alors plus ces en-têtes.
 */
import type { StaffRole } from "./types";

export interface DevIdentity {
  /** Clé stable du profil de dev (sélecteur). */
  key: string;
  label: string;
  /** `null` pour un visiteur : aucun en-tête envoyé. */
  userId: string | null;
  /** Établissement d'un responsable (IIT ou ISB) ; `null` sinon. */
  institutionId: string | null;
  roles: StaffRole[];
  space: "visitor" | "staff";
}

/**
 * Profils de dev : identifiants fixes, liés à aucune personne réelle. Pas de candidat : l'import
 * n'en crée aucun, on passe par un vrai compte (`/inscription`). Les lignes staff
 * [rôle, libellé, compte, établissement] recopient `backend/scripts/dev_accounts.py` ;
 * `backend/tests/verification/test_selecteur_de_role.py` les lit et échoue si elles divergent.
 */
export const DEV_IDENTITIES: readonly DevIdentity[] = [
  { key: "visitor", label: "Visiteur (sans compte)", userId: null, institutionId: null, roles: [], space: "visitor" },
  ...(
    [
      ["iit_academic_lead", "Staff · responsable IIT", "5eed0000-0000-4000-8000-000000000001", "5eed0000-0000-4000-8000-000000001001"],
      ["isb_academic_lead", "Staff · responsable ISB", "5eed0000-0000-4000-8000-000000000003", "5eed0000-0000-4000-8000-000000001002"],
      ["interview_lead", "Staff · responsable entretiens", "5eed0000-0000-4000-8000-000000000004", null],
      ["direction", "Staff · direction", "5eed0000-0000-4000-8000-000000000005", null],
      ["platform_admin", "Staff · administrateur", "5eed0000-0000-4000-8000-000000000006", null],
    ] as const satisfies readonly (readonly [StaffRole, string, string, string | null])[]
  ).map(
    ([role, label, userId, institutionId]): DevIdentity => ({
      key: role,
      label,
      userId,
      institutionId,
      roles: [role],
      space: "staff",
    }),
  ),
];

export const DEFAULT_DEV_IDENTITY: DevIdentity = DEV_IDENTITIES[0];

const STORAGE_KEY = "sc_dev_identity";

let current: DevIdentity = DEFAULT_DEV_IDENTITY;
const listeners = new Set<() => void>();

export function getDevIdentity(): DevIdentity {
  return current;
}

export function setDevIdentity(key: string): void {
  const next = DEV_IDENTITIES.find((d) => d.key === key) ?? DEFAULT_DEV_IDENTITY;
  current = next;
  try {
    window.localStorage.setItem(STORAGE_KEY, next.key);
  } catch {
    // Stockage indisponible (navigation privée) : on garde l'état en mémoire.
  }
  listeners.forEach((l) => l());
}

/** Relit le choix mémorisé, ou le paramètre d'URL `?dev_role=`. */
export function loadDevIdentity(): void {
  try {
    const fromUrl = new URLSearchParams(window.location.search).get("dev_role");
    if (fromUrl && DEV_IDENTITIES.some((d) => d.key === fromUrl)) {
      setDevIdentity(fromUrl);
      return;
    }
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved && saved !== current.key) {
      current = DEV_IDENTITIES.find((d) => d.key === saved) ?? DEFAULT_DEV_IDENTITY;
      listeners.forEach((l) => l());
    }
  } catch {
    // Ignoré.
  }
}

export function subscribeDevIdentity(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** En-têtes d'auth simulée ; vide pour un visiteur. Rôles séparés par des virgules. */
export function devAuthHeaders(identity: DevIdentity = current): Record<string, string> {
  if (!identity.userId) return {};
  return {
    "X-Dev-User-Id": identity.userId,
    "X-Dev-Roles": identity.roles.join(","),
    ...(identity.institutionId ? { "X-Dev-Institution-Id": identity.institutionId } : {}),
  };
}

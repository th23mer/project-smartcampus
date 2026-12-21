/**
 * Règles d'affichage des actions proposées par l'agent (ADR-07 : scénarios guidés).
 *
 * - `create_account`, `complete_profile` et `view_preregistration` sont des liens vers la page concernée (aucun appel au chat) ;
 * - les autres actions envoient un message `{type: "action"}` ; seules celles de la **dernière**
 *   réponse sont actives (les anciennes ne reflètent plus l'état de la conversation) ;
 * - une action sans identifiant (ancien secours) est inactive.
 */
import type { SuggestedAction } from "@/lib/api/chat-types";

export type ActionMode = "link" | "send" | "disabled";

export const LINK_ACTIONS: Record<string, string> = {
  create_account: "/inscription",
  complete_profile: "/candidat/profil",
  view_preregistration: "/candidat/pre-inscription",
};

export function actionMode(action: SuggestedAction, { isLast, busy }: { isLast: boolean; busy: boolean }): ActionMode {
  if (LINK_ACTIONS[action.type]) return "link";
  if (!action.id || !isLast || busy) return "disabled";
  return "send";
}

/** Texte de confirmation pour une action qui exige un accord explicite (HITL côté candidat). */
export function confirmationText(action: SuggestedAction): string | null {
  return action.requires_confirmation ? `Confirmer : « ${action.label} » ?` : null;
}

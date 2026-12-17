/**
 * Retours 👍/👎 sur les réponses de l'agent (ADR-07 §6 : collecte pour le RLHF).
 *
 * - `submitFeedback` : `POST /conversations/{cid}/messages/{mid}/feedback` (un second envoi
 *   remplace le premier côté serveur) ; en mode simulé, rien ne part sur le réseau ;
 * - `rememberFeedback` / `recallFeedback` : état mémorisé localement après l'envoi (le bouton
 *   choisi reste affiché au rechargement), clé par identifiant de message.
 */
import { api } from "@/lib/api/client";
import type { FeedbackRating, FeedbackReason, FeedbackRequest, FeedbackResponse } from "@/lib/api/chat-types";
import { newUuid } from "@/lib/auth/session";

/** Libellés français des raisons (valeurs de `FEEDBACK_REASON`, backend). */
export const FEEDBACK_REASON_LABELS: Record<FeedbackReason, string> = {
  incorrect_information: "Information incorrecte",
  outdated_information: "Information dépassée",
  not_understood: "Ma question n'a pas été comprise",
  wrong_language: "Mauvaise langue",
  incomplete: "Réponse incomplète",
  other: "Autre",
};

export const FEEDBACK_REASONS = Object.keys(FEEDBACK_REASON_LABELS) as FeedbackReason[];

export const COMMENT_MAX = 1000;

const STORAGE_PREFIX = "sc_feedback:";

/** Sous-ensemble de `Storage` (injectable pour les tests). */
export type KeyValueStore = Pick<Storage, "getItem" | "setItem">;

function defaultStore(): KeyValueStore | null {
  return typeof window !== "undefined" && window.localStorage ? window.localStorage : null;
}

export function rememberFeedback(messageId: string, rating: FeedbackRating, store = defaultStore()): void {
  try {
    store?.setItem(STORAGE_PREFIX + messageId, rating);
  } catch {
    // Stockage plein ou interdit : l'état reste en mémoire pour la session.
  }
}

export function recallFeedback(messageId: string, store = defaultStore()): FeedbackRating | null {
  try {
    const v = store?.getItem(STORAGE_PREFIX + messageId);
    return v === "up" || v === "down" ? v : null;
  } catch {
    return null;
  }
}

/** Nettoie le corps : raison seulement pour 👎, commentaire vide → absent, tronqué à 1 000. */
export function buildFeedbackBody(
  rating: FeedbackRating,
  reason?: FeedbackReason | null,
  comment?: string | null,
): FeedbackRequest {
  const body: FeedbackRequest = { rating };
  if (rating === "down" && reason) body.reason = reason;
  const clean = comment?.trim().slice(0, COMMENT_MAX);
  if (rating === "down" && clean) body.comment = clean;
  return body;
}

export async function submitFeedback(
  conversationId: string,
  messageId: string,
  body: FeedbackRequest,
  { mock = false, store = defaultStore() }: { mock?: boolean; store?: KeyValueStore | null } = {},
): Promise<FeedbackRating> {
  if (!mock) {
    await api.post<FeedbackResponse>(
      `/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/feedback`,
      body,
      { skipDevAuth: true, idempotencyKey: newUuid() },
    );
  }
  rememberFeedback(messageId, body.rating, store);
  return body.rating;
}

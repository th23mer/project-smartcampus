"use client";

/**
 * Boutons 👍/👎 sous une réponse de l'agent (ADR-07 §6). 👎 ouvre un petit choix de raison et
 * un commentaire facultatif ; l'état choisi est mémorisé localement après l'envoi.
 */
import { useState } from "react";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { FeedbackRating, FeedbackReason } from "@/lib/api/chat-types";
import { userMessage, apiErrorFromException } from "@/lib/api/errors";
import {
  COMMENT_MAX,
  FEEDBACK_REASONS,
  FEEDBACK_REASON_LABELS,
  buildFeedbackBody,
  recallFeedback,
  submitFeedback,
} from "@/lib/chat/feedback";
import { cn } from "@/lib/utils";

export function FeedbackBar({
  conversationId,
  messageId,
  mock = false,
}: {
  conversationId: string;
  messageId: string;
  mock?: boolean;
}) {
  const [sent, setSent] = useState<FeedbackRating | null>(() => recallFeedback(messageId));
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState<FeedbackReason | null>(null);
  const [comment, setComment] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function send(rating: FeedbackRating) {
    setPending(true);
    setError(null);
    try {
      setSent(await submitFeedback(conversationId, messageId, buildFeedbackBody(rating, reason, comment), { mock }));
      setAsking(false);
    } catch (err) {
      setError(userMessage(apiErrorFromException(err)));
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="flex flex-col gap-1.5 text-xs text-muted-foreground">
      <div className="flex items-center gap-1" role="group" aria-label="Évaluer cette réponse">
        <Button
          size="icon"
          variant="ghost"
          className={cn("size-7", sent === "up" && "text-emerald-600")}
          aria-pressed={sent === "up"}
          aria-label="Réponse utile"
          disabled={pending}
          onClick={() => void send("up")}
        >
          <ThumbsUp className="size-3.5" />
        </Button>
        <Button
          size="icon"
          variant="ghost"
          className={cn("size-7", sent === "down" && "text-red-600")}
          aria-pressed={sent === "down"}
          aria-label="Réponse pas utile"
          disabled={pending}
          onClick={() => setAsking((v) => !v)}
        >
          <ThumbsDown className="size-3.5" />
        </Button>
        {sent && !asking && <span>Merci pour ton retour.</span>}
        {error && (
          <span className="text-red-700 dark:text-red-400" role="alert">
            {error}
          </span>
        )}
      </div>

      {asking && (
        <form
          className="flex max-w-md flex-col gap-2 rounded-lg border bg-background p-2"
          onSubmit={(e) => {
            e.preventDefault();
            void send("down");
          }}
        >
          <p className="font-medium text-foreground">Qu&apos;est-ce qui n&apos;allait pas ?</p>
          <div className="flex flex-wrap gap-1.5">
            {FEEDBACK_REASONS.map((r) => (
              <Button
                key={r}
                type="button"
                size="sm"
                variant={reason === r ? "default" : "outline"}
                className="h-7 text-xs"
                aria-pressed={reason === r}
                onClick={() => setReason(reason === r ? null : r)}
              >
                {FEEDBACK_REASON_LABELS[r]}
              </Button>
            ))}
          </div>
          <Textarea
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            maxLength={COMMENT_MAX}
            rows={2}
            placeholder="Commentaire (facultatif)"
            aria-label="Commentaire facultatif"
            className="min-h-12 text-xs"
          />
          <div className="flex justify-end gap-2">
            <Button type="button" size="sm" variant="ghost" className="h-7 text-xs" onClick={() => setAsking(false)}>
              Annuler
            </Button>
            <Button type="submit" size="sm" className="h-7 text-xs" disabled={pending}>
              Envoyer
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}

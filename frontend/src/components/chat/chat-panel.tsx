"use client";

/**
 * Composant de conversation : bulles, puces d'outils, cartes sources (F1),
 * secours déterministe, actions proposées (seules celles de la dernière réponse sont actives),
 * retours 👍/👎, zone de saisie et bouton micro (désactivé pour l'instant).
 * Branché sur l'API (session visiteur + conversation, E3).
 */
import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Loader2, MessageSquarePlus, Mic, RotateCcw, SendHorizontal, Check, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Textarea } from "@/components/ui/textarea";
import { SourceCard } from "./source-card";
import { FeedbackBar } from "./feedback-bar";
import type { SuggestedAction, ToolCall } from "@/lib/api/chat-types";
import { initialTurnState, type ChatTurnState } from "@/lib/api/sse";
import { ApiError, apiErrorFromException, userMessage } from "@/lib/api/errors";
import { turnsFromMessages } from "@/lib/chat/history";
import {
  currentConversationId,
  resetChat,
  resumeLatestConversation,
  sendChatAction,
  sendChatMessage,
} from "@/lib/chat/transport";
import { LINK_ACTIONS, actionMode, confirmationText } from "@/lib/chat/actions";
import { cn } from "@/lib/utils";

interface Turn {
  key: number;
  userText: string;
  /** Présente si le tour vient d'un clic sur une action proposée. */
  action?: SuggestedAction;
  state: ChatTurnState;
}

type ChatInput = { kind: "text"; text: string } | { kind: "action"; action: SuggestedAction };

const SUGGESTIONS = [
  "slm, 9adech el frais mta3 licence génie logiciel ?",
  "Quelle différence entre la Prépa et la Licence ?",
];

const MAX_LEN = 2000;

function ToolChip({ call }: { call: ToolCall }) {
  const running = call.status === "running";
  return (
    <span className="inline-flex items-center gap-1 rounded-full border bg-background px-2 py-0.5 text-[11px] text-muted-foreground">
      {running ? (
        <Loader2 className="size-3 animate-spin" aria-hidden />
      ) : call.status === "succeeded" ? (
        <Check className="size-3 text-emerald-600" aria-hidden />
      ) : (
        <X className="size-3 text-red-600" aria-hidden />
      )}
      {call.display_label}
      {call.kind === "deterministic" && <span className="text-[10px] opacity-70">· code</span>}
    </span>
  );
}

/** Action proposée : lien (créer un compte, compléter le profil) ou envoi au chat ; dernière réponse seulement. */
function ActionButton({
  action,
  isLast,
  busy,
  onAction,
}: {
  action: SuggestedAction;
  isLast: boolean;
  busy: boolean;
  onAction: (action: SuggestedAction) => void;
}) {
  const mode = actionMode(action, { isLast, busy });
  if (mode === "link") {
    return (
      <Button asChild size="sm" variant="outline" className="h-7 text-xs">
        <Link href={LINK_ACTIONS[action.type]}>{action.label}</Link>
      </Button>
    );
  }
  return (
    <Button
      size="sm"
      variant="outline"
      className="h-auto min-h-7 max-w-full whitespace-normal py-1 text-start text-xs"
      disabled={mode === "disabled"}
      title={mode === "disabled" && !isLast ? "Action d'une réponse précédente" : undefined}
      onClick={() => {
        const question = confirmationText(action);
        if (question && !window.confirm(question)) return;
        onAction(action);
      }}
    >
      {action.label}
    </Button>
  );
}

interface AssistantTurnProps {
  turn: Turn;
  isLast: boolean;
  busy: boolean;
  onRetry: () => void;
  onAction: (action: SuggestedAction) => void;
}

function AssistantTurn({ turn, isLast, busy, onRetry, onAction }: AssistantTurnProps) {
  const { state } = turn;
  const answer = state.assistantMessage;
  const conversationId = answer?.conversation_id ?? currentConversationId();
  const streaming = state.status === "streaming";
  return (
    <div className="flex flex-col items-start gap-2">
      {state.toolCalls.length > 0 && (
        <div className="flex flex-wrap gap-1.5" aria-label="Outils consultés">
          {state.toolCalls.map((c) => (
            <ToolChip key={c.id} call={c} />
          ))}
        </div>
      )}

      {(state.text || streaming) && state.status !== "fallback" && (
        <div className="max-w-[85%] whitespace-pre-line rounded-2xl rounded-ss-sm bg-muted px-4 py-2.5 text-sm leading-relaxed">
          {state.text || <span className="text-muted-foreground">L&apos;assistant réfléchit…</span>}
          {streaming && state.text && <span className="ms-0.5 inline-block h-4 w-1.5 animate-pulse bg-foreground/50 align-middle" />}
        </div>
      )}

      {/* Emplacement des cartes sources officielles (F1). */}
      {state.citations.length > 0 && (
        <section className="grid w-full max-w-[85%] gap-2 sm:grid-cols-2" aria-label="Sources officielles">
          {state.citations.map((c) => (
            <SourceCard key={c.id} citation={c} />
          ))}
        </section>
      )}

      {state.assistantMessage?.grounding?.status === "no_official_source" && (
        <Badge variant="outline" className="border-amber-400 text-amber-700 dark:text-amber-300">
          Aucune source officielle trouvée
        </Badge>
      )}

      {state.status === "fallback" && state.fallback && (
        <div className="max-w-[85%] rounded-2xl border border-amber-300 bg-amber-50 px-4 py-2.5 text-sm dark:bg-amber-950/40">
          <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-300">
            Assistant indisponible · réponse de secours
          </p>
          <p>{state.fallback.text}</p>
          {state.fallback.links.length > 0 && (
            <ul className="mt-2 list-disc ps-5 text-xs">
              {state.fallback.links.map((l) => (
                <li key={l.title}>{l.title}</li>
              ))}
            </ul>
          )}
          {state.fallback.suggested_actions.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {state.fallback.suggested_actions.map((a) => (
                <ActionButton key={a.id ?? a.type} action={a} isLast={isLast} busy={busy} onAction={onAction} />
              ))}
            </div>
          )}
        </div>
      )}

      {state.error && state.status !== "fallback" && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-red-700 dark:text-red-400" role="alert">
          <span>{userMessage(state.error)}</span>
          {state.error instanceof ApiError && state.error.code === "VISITOR_QUOTA_EXCEEDED" ? (
            <Button asChild size="sm" variant="outline" className="h-7 text-xs">
              <Link href="/inscription">Créer un compte pour continuer</Link>
            </Button>
          ) : (
            <Button size="sm" variant="ghost" className="h-7 px-2" onClick={onRetry}>
              <RotateCcw className="size-3.5" /> Réessayer
            </Button>
          )}
        </div>
      )}

      {answer?.suggested_actions && answer.suggested_actions.length > 0 && (
        <div className="flex flex-wrap gap-1.5" aria-label="Actions proposées">
          {answer.suggested_actions.map((a) => (
            <ActionButton key={a.id ?? a.type} action={a} isLast={isLast} busy={busy} onAction={onAction} />
          ))}
        </div>
      )}

      {state.status === "completed" && answer?.id && conversationId && (
        <FeedbackBar conversationId={conversationId} messageId={answer.id} />
      )}
    </div>
  );
}

export function ChatPanel({
  className,
  resume = false,
  intro = "Pose ta question sur l'IIT ou l'ISB : formations, conditions, frais, passerelles.",
  suggestions = SUGGESTIONS,
}: {
  className?: string;
  /** Reprend la dernière conversation du candidat connecté et propose d'en ouvrir une nouvelle. */
  resume?: boolean;
  intro?: string;
  suggestions?: readonly string[];
}) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(resume);
  const [loadError, setLoadError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const keyRef = useRef(0);

  const quota = [...turns].reverse().find((t) => t.state.quota)?.state.quota ?? null;

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns]);

  useEffect(() => () => abortRef.current?.abort(), []);

  useEffect(() => {
    if (!resume) return;
    let active = true;
    resumeLatestConversation()
      .then((messages) => {
        if (active) setTurns(turnsFromMessages(messages).map((t) => ({ ...t, key: ++keyRef.current })));
      })
      .catch((err) => {
        if (active) setLoadError(userMessage(apiErrorFromException(err)));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [resume]);

  function startNew() {
    resetChat();
    setTurns([]);
    setLoadError(null);
  }

  async function send(text: string) {
    return submit({ kind: "text", text });
  }

  async function submit(input: ChatInput) {
    const clean = input.kind === "text" ? input.text.trim().slice(0, MAX_LEN) : input.action.label;
    if (!clean || busy || loading) return;
    const key = ++keyRef.current;
    const update = (state: ChatTurnState) =>
      setTurns((prev) => prev.map((t) => (t.key === key ? { ...t, state } : t)));

    const action = input.kind === "action" ? input.action : undefined;
    setTurns((prev) => [...prev, { key, userText: clean, action, state: initialTurnState }]);
    if (input.kind === "text") setInput("");
    setBusy(true);
    abortRef.current = new AbortController();
    try {
      const options = { signal: abortRef.current.signal, onEvent: (_ev: unknown, state: ChatTurnState) => update(state) };
      const final = action ? await sendChatAction(action, options) : await sendChatMessage(clean, options);
      update(final);
    } catch (err) {
      update({ ...initialTurnState, status: "error", error: apiErrorFromException(err) });
    } finally {
      setBusy(false);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void send(input);
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void send(input);
    }
  }

  return (
    <div className={cn("flex h-full min-h-[28rem] flex-col rounded-xl border bg-card shadow-sm", className)}>
      <div className="flex items-center justify-between border-b px-4 py-2.5">
        <div>
          <p className="text-sm font-semibold">Assistant d&apos;orientation</p>
          <p className="text-xs text-muted-foreground">Français · tunisien · arabizi</p>
        </div>
        <div className="flex items-center gap-2">
          {resume && turns.length > 0 && (
            <Button size="sm" variant="ghost" className="h-7 text-xs" disabled={busy} onClick={startNew}>
              <MessageSquarePlus className="size-3.5" /> Nouvelle conversation
            </Button>
          )}
          {quota && (
            <Badge
              variant="outline"
              className="text-[10px]"
              title="Messages sans compte sur 24 h : crée un compte pour continuer sans limite."
            >
              {quota.messages_used}/{quota.messages_limit} messages
            </Badge>
          )}
        </div>
      </div>

      <div className="flex-1 space-y-5 overflow-y-auto px-4 py-4" aria-live="polite">
        {loadError && (
          <p className="text-sm text-red-700 dark:text-red-400" role="alert">
            Conversation précédente non chargée : {loadError}
          </p>
        )}
        {loading && (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden /> Chargement de ta conversation…
          </p>
        )}
        {!loading && turns.length === 0 && (
          <div className="flex h-full flex-col items-center justify-center gap-3 text-center text-sm text-muted-foreground">
            <p>{intro}</p>
            <div className="flex flex-wrap justify-center gap-2">
              {suggestions.map((s) => (
                <Button
                  key={s}
                  variant="outline"
                  size="sm"
                  className="h-auto whitespace-normal py-1.5 text-xs"
                  onClick={() => void send(s)}
                >
                  {s}
                </Button>
              ))}
            </div>
          </div>
        )}
        {turns.map((t, i) => (
          <div key={t.key} className="space-y-2">
            <div className="flex justify-end">
              <div
                className={cn(
                  "max-w-[85%] rounded-2xl rounded-se-sm bg-primary px-4 py-2.5 text-sm text-primary-foreground",
                  t.action && "italic",
                )}
              >
                {t.action ? t.action.label : (t.state.userMessage?.text ?? t.userText)}
              </div>
            </div>
            <AssistantTurn
              turn={t}
              isLast={i === turns.length - 1}
              busy={busy}
              onRetry={() => void submit(t.action ? { kind: "action", action: t.action } : { kind: "text", text: t.userText })}
              onAction={(a) => void submit({ kind: "action", action: a })}
            />
          </div>
        ))}
        <div ref={bottomRef} />
      </div>

      <form onSubmit={onSubmit} className="flex items-end gap-2 border-t p-3">
        <Textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Écris ton message… (Entrée pour envoyer)"
          aria-label="Votre message"
          maxLength={MAX_LEN}
          rows={1}
          className="max-h-32 min-h-10 resize-none"
        />
        <Button
          type="button"
          variant="outline"
          size="icon"
          disabled
          aria-label="Message vocal (bientôt disponible)"
          title="Message vocal : bientôt disponible"
        >
          <Mic />
        </Button>
        <Button type="submit" size="icon" disabled={busy || loading || !input.trim()} aria-label="Envoyer">
          {busy ? <Loader2 className="animate-spin" /> : <SendHorizontal className="rtl:-scale-x-100" />}
        </Button>
      </form>
    </div>
  );
}

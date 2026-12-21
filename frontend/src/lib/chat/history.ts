/**
 * Reprise d'une conversation enregistrée : messages de l'API → tours affichés par le chat.
 * Un tour = un message du candidat et la réponse qui le suit. Un message resté sans réponse
 * (assistant indisponible) est affiché seul.
 */
import type { ChatMessage } from "@/lib/api/chat-types";
import { initialTurnState, type ChatTurnState } from "@/lib/api/sse";

export interface HistoryTurn {
  userText: string;
  state: ChatTurnState;
}

export function turnsFromMessages(messages: ChatMessage[]): HistoryTurn[] {
  const turns: HistoryTurn[] = [];
  for (const message of messages) {
    if (message.role === "user") {
      turns.push({
        userText: message.text ?? "",
        state: { ...initialTurnState, status: "completed", userMessage: message },
      });
    } else if (message.role === "assistant") {
      const last = turns.at(-1);
      // Historique tronqué : la réponse peut arriver sans sa question.
      if (!last || last.state.assistantMessage) continue;
      last.state = {
        ...last.state,
        assistantMessage: message,
        text: message.text ?? "",
        citations: message.citations ?? [],
        toolCalls: message.tool_calls ?? [],
      };
    }
  }
  return turns;
}

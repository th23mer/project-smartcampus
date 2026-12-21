import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatMessage } from "@/lib/api/chat-types";
import { canSubmit, type Preregistration } from "@/lib/api/preregistrations";
import { resetAuthForTests } from "@/lib/auth/session";
import { setAccessToken } from "@/lib/auth/token";
import { turnsFromMessages } from "../history";
import { currentConversationId, resetChat, resumeLatestConversation, sendChatMessage } from "../transport";

const msg = (id: string, role: ChatMessage["role"], text: string, extra: Partial<ChatMessage> = {}): ChatMessage => ({
  id,
  role,
  text,
  ...extra,
});

function stub(handlers: Record<string, unknown>): string[] {
  const calls: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const key = `${init.method} ${new URL(String(url)).pathname.replace("/api/v1", "")}`;
    calls.push(key);
    if (!(key in handlers)) throw new Error(`route non prévue : ${key}`);
    return Response.json(handlers[key]);
  });
  return calls;
}

beforeEach(() => {
  resetAuthForTests();
  resetChat();
});
afterEach(() => vi.unstubAllGlobals());

describe("reprise de la conversation", () => {
  it("associe chaque réponse à sa question et garde les boutons", () => {
    const button = { id: "a", type: "choose", label: "Oui", requires_confirmation: false, payload: {} };
    const turns = turnsFromMessages([
      msg("0", "assistant", "réponse dont la question n'est pas chargée"),
      msg("1", "user", "Bonjour"),
      msg("2", "assistant", "Salut"),
      msg("3", "user", "sans réponse"),
      msg("4", "user", "Mon test"),
      msg("5", "assistant", "On commence ?", { suggested_actions: [button] }),
    ]);
    expect(turns.map((t) => [t.userText, t.state.text])).toEqual([
      ["Bonjour", "Salut"],
      ["sans réponse", ""],
      ["Mon test", "On commence ?"],
    ]);
    expect(turns[2].state.assistantMessage?.suggested_actions).toEqual([button]);
  });

  it("candidat : le message suivant part dans la conversation reprise", async () => {
    setAccessToken("jeton");
    const calls = stub({
      "GET /conversations": { items: [{ id: "conv-9" }] },
      "GET /conversations/conv-9/messages": { items: [msg("1", "user", "Bonjour")] },
      "POST /conversations/conv-9/messages": {
        user_message: msg("2", "user", "B"),
        assistant_message: msg("3", "assistant", "Question 2"),
        quota: null,
      },
    });
    expect(await resumeLatestConversation()).toHaveLength(1);
    expect(currentConversationId()).toBe("conv-9");
    expect((await sendChatMessage("B")).text).toBe("Question 2");
    expect(calls).not.toContain("POST /conversations");
  });

  it("visiteur : rien n'est relu", async () => {
    const calls = stub({});
    expect(await resumeLatestConversation()).toEqual([]);
    expect(calls).toEqual([]);
  });
});

it("seuls un brouillon ou un dossier à compléter peuvent être soumis", () => {
  const status = (s: Preregistration["status"]) => canSubmit({ status: s } as Preregistration);
  expect([status("draft"), status("incomplete"), status("under_review"), status("rejected")]).toEqual([true, true, false, false]);
});

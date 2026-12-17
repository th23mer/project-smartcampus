import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetAuthForTests } from "@/lib/auth/session";
import type { SuggestedAction } from "@/lib/api/chat-types";
import { consumeChatStream } from "@/lib/api/sse";
import { actionMode, confirmationText } from "../actions";
import {
  FEEDBACK_REASONS,
  FEEDBACK_REASON_LABELS,
  buildFeedbackBody,
  recallFeedback,
  rememberFeedback,
  submitFeedback,
  type KeyValueStore,
} from "../feedback";
import { buildMockEvents, createMockActionStream } from "../mock-stream";
import { currentConversationId, resetChat, sendChatAction, sendChatMessage } from "../transport";
import { editableConsents, type Consent } from "@/lib/api/consents";

type Call = { method: string; path: string; body: unknown };

function memoryStore(): KeyValueStore & { data: Map<string, string> } {
  const data = new Map<string, string>();
  return { data, getItem: (k) => data.get(k) ?? null, setItem: (k, v) => void data.set(k, v) };
}

function route(handlers: Record<string, () => Response>, calls: Call[]) {
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const path = new URL(String(url)).pathname.replace("/api/v1", "").replace(/conv-\d/, ":id").replace(/msg-\d/, ":mid");
    calls.push({ method: String(init.method), path, body: init.body ? JSON.parse(String(init.body)) : null });
    const h = handlers[`${init.method} ${path}`];
    if (!h) throw new Error(`route non prévue : ${init.method} ${path}`);
    return h();
  });
}

beforeEach(() => {
  resetAuthForTests();
  resetChat();
});
afterEach(() => vi.unstubAllGlobals());

const ACTION: SuggestedAction = {
  id: "act-1",
  type: "start_preregistration",
  label: "Commencer ma pré-inscription",
  requires_confirmation: false,
  payload: { programme_code: "LIC-GL" },
};

describe("retours 👍/👎", () => {
  it("libellés français pour chaque raison du backend", () => {
    expect(FEEDBACK_REASONS).toEqual([
      "incorrect_information",
      "outdated_information",
      "not_understood",
      "wrong_language",
      "incomplete",
      "other",
    ]);
    for (const r of FEEDBACK_REASONS) expect(FEEDBACK_REASON_LABELS[r]).toMatch(/\S/);
  });

  it("corps nettoyé : raison et commentaire seulement pour 👎", () => {
    expect(buildFeedbackBody("up", "incomplete", "bien")).toEqual({ rating: "up" });
    expect(buildFeedbackBody("down", "wrong_language", "  en français svp ")).toEqual({
      rating: "down",
      reason: "wrong_language",
      comment: "en français svp",
    });
    expect(buildFeedbackBody("down", null, "   ")).toEqual({ rating: "down" });
    expect(buildFeedbackBody("down", null, "x".repeat(1500)).comment).toHaveLength(1000);
  });

  it("envoie le retour puis le mémorise localement", async () => {
    const calls: Call[] = [];
    route({ "POST /conversations/:id/messages/:mid/feedback": () => Response.json({ id: "f" }, { status: 201 }) }, calls);
    const store = memoryStore();
    expect(recallFeedback("msg-1", store)).toBeNull();
    await submitFeedback("conv-1", "msg-1", { rating: "down", reason: "incomplete" }, { store });
    expect(calls).toEqual([
      { method: "POST", path: "/conversations/:id/messages/:mid/feedback", body: { rating: "down", reason: "incomplete" } },
    ]);
    expect(recallFeedback("msg-1", store)).toBe("down");
  });

  it("échec réseau : rien n'est mémorisé", async () => {
    route(
      {
        "POST /conversations/:id/messages/:mid/feedback": () =>
          Response.json({ error: { code: "NOT_FOUND", message: "x", details: null, request_id: "r" } }, { status: 404 }),
      },
      [],
    );
    const store = memoryStore();
    await expect(submitFeedback("conv-1", "msg-1", { rating: "up" }, { store })).rejects.toThrow();
    expect(recallFeedback("msg-1", store)).toBeNull();
  });

  it("mode simulé : pas d'appel réseau", async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    const store = memoryStore();
    rememberFeedback("m", "up", store);
    expect(await submitFeedback("c", "m", { rating: "down" }, { mock: true, store })).toBe("down");
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(recallFeedback("m", store)).toBe("down");
  });
});

describe("actions proposées", () => {
  it("seules les actions de la dernière réponse sont actives", () => {
    expect(actionMode(ACTION, { isLast: true, busy: false })).toBe("send");
    expect(actionMode(ACTION, { isLast: false, busy: false })).toBe("disabled");
    expect(actionMode(ACTION, { isLast: true, busy: true })).toBe("disabled");
    expect(actionMode({ ...ACTION, id: undefined }, { isLast: true, busy: false })).toBe("disabled");
    expect(actionMode({ ...ACTION, type: "create_account" }, { isLast: false, busy: false })).toBe("link");
  });

  it("confirmation demandée seulement si l'action l'exige", () => {
    expect(confirmationText(ACTION)).toBeNull();
    expect(confirmationText({ ...ACTION, requires_confirmation: true })).toContain(ACTION.label);
  });

  it("un clic envoie {type: action, action_id, payload} sur la conversation courante", async () => {
    const calls: Call[] = [];
    const reply = {
      user_message: { id: "u", role: "user", text: "" },
      assistant_message: {
        id: "a",
        role: "assistant",
        text: "Très bien.",
        route: "action",
        suggested_actions: [{ ...ACTION, id: "act-2" }],
      },
      quota: null,
    };
    route(
      {
        "POST /visitor-sessions": () => Response.json({ id: "vs" }, { status: 201 }),
        "POST /conversations": () => Response.json({ id: "conv-1" }, { status: 201 }),
        "POST /conversations/:id/messages": () => Response.json(reply),
      },
      calls,
    );
    await sendChatMessage("Bonjour");
    expect(currentConversationId()).toBe("conv-1");
    const state = await sendChatAction(ACTION);
    const last = calls.at(-1)!;
    expect(last.path).toBe("/conversations/:id/messages");
    const body = last.body as { client_message_id: string; content: unknown };
    expect(body.content).toEqual({ type: "action", action_id: "act-1", payload: { programme_code: "LIC-GL" } });
    expect(body.client_message_id).toMatch(/[0-9a-f-]{36}/);
    expect(body.client_message_id).not.toBe((calls.at(-2)!.body as { client_message_id: string }).client_message_id);
    expect(state.assistantMessage?.route).toBe("action");
    expect(state.assistantMessage?.suggested_actions?.[0].id).toBe("act-2");
  });

  it("refuse une action sans identifiant", async () => {
    await expect(sendChatAction({ ...ACTION, id: undefined })).rejects.toThrow(/identifiant/);
  });

  it("le faux flux fournit des actions avec identifiant et une réponse aux clics", async () => {
    const completed = buildMockEvents("9adech el frais ?").find((e) => e.event === "message.completed");
    expect(completed?.event).toBe("message.completed");
    if (completed?.event === "message.completed") {
      for (const a of completed.data.assistant_message.suggested_actions ?? []) expect(a.id).toBeTruthy();
    }
    const state = await consumeChatStream(createMockActionStream(ACTION, 0));
    expect(state.status).toBe("completed");
    expect(state.assistantMessage?.route).toBe("action");
    expect(state.text).toContain(ACTION.label);
  });
});

describe("consentements de l'espace candidat", () => {
  it("garde les consentements modifiables, model_improvement en premier", () => {
    const all: Consent[] = [
      { consent_type: "data_processing", granted: true, recorded_at: "x", editable: false },
      { consent_type: "contact_by_email", granted: false, recorded_at: null, editable: true },
      { consent_type: "model_improvement", granted: false, recorded_at: null, editable: true },
    ];
    expect(editableConsents(all).map((c) => c.consent_type)).toEqual(["model_improvement", "contact_by_email"]);
  });
});

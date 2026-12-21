import type { Metadata } from "next";
import { ChatPanel } from "@/components/chat/chat-panel";

export const metadata: Metadata = { title: "Assistant" };

/** Démarches guidées de l'agent, dans l'ordre du parcours. */
const SUGGESTIONS = [
  "Je veux m'inscrire",
  "Je veux passer mon test",
  "Je veux réserver mon entretien",
] as const;

export default function Page() {
  return (
    <div className="mx-auto flex h-[calc(100dvh-9.5rem)] max-w-4xl flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Assistant</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Pose tes questions et fais tes démarches ici : pré-inscription, test, entretien.
        </p>
      </div>
      <ChatPanel
        resume
        className="min-h-0 flex-1"
        intro="Une question, ou une démarche à commencer ?"
        suggestions={SUGGESTIONS}
      />
    </div>
  );
}

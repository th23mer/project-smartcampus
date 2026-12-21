"use client";

/**
 * Deux voyants : l'API (`GET /health`) et le modèle d'IA (`GET /health/llm`), relus toutes les
 * 30 s. Vert : en marche ; rouge : arrêté. Sans API, l'état du modèle est inconnu (gris).
 */
import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { cn } from "@/lib/utils";

type Status = "checking" | "ok" | "degraded" | "down" | "unknown";

const API_LABELS: Record<Status, string> = {
  checking: "API…",
  ok: "API en ligne",
  degraded: "API dégradée",
  down: "API hors ligne",
  unknown: "API",
};

const LLM_LABELS: Record<Status, string> = {
  checking: "Modèle IA…",
  ok: "Modèle IA en ligne",
  degraded: "Modèle IA",
  down: "Modèle IA arrêté",
  unknown: "Modèle IA : état inconnu",
};

const DOTS: Record<Status, string> = {
  checking: "bg-muted-foreground animate-pulse",
  ok: "bg-emerald-500",
  degraded: "bg-amber-500",
  down: "bg-red-500",
  unknown: "bg-muted-foreground",
};

export function BackendStatus({ className }: { className?: string }) {
  const [apiStatus, setApiStatus] = useState<Status>("checking");
  const [llmStatus, setLlmStatus] = useState<Status>("checking");

  useEffect(() => {
    let active = true;
    let controller: AbortController | null = null;

    async function check() {
      controller?.abort();
      const current = (controller = new AbortController());
      const timeout = setTimeout(() => current.abort(), 8000);
      const [health, llm] = await Promise.allSettled([
        api.getHealth(current.signal),
        api.getLlmHealth(current.signal),
      ]);
      clearTimeout(timeout);
      if (!active || controller !== current) return;
      setApiStatus(health.status === "rejected" ? "down" : health.value.status === "ok" ? "ok" : "degraded");
      setLlmStatus(llm.status === "rejected" ? "unknown" : llm.value.status === "ok" ? "ok" : "down");
    }

    void check();
    const timer = setInterval(() => void check(), 30_000);
    return () => {
      active = false;
      clearInterval(timer);
      controller?.abort();
    };
  }, []);

  return (
    <span className={cn("inline-flex items-center gap-2", className)}>
      <Pill status={apiStatus} label={API_LABELS[apiStatus]} title="Serveur de l'application" />
      <Pill
        status={llmStatus}
        label={LLM_LABELS[llmStatus]}
        title="Modèle de langue : sans lui, l'agent ne répond qu'aux parcours guidés et les rapports de test attendent."
      />
    </span>
  );
}

function Pill({ status, label, title }: { status: Status; label: string; title: string }) {
  return (
    <span
      role="status"
      aria-live="polite"
      title={title}
      className="inline-flex items-center gap-2 rounded-full border px-2.5 py-1 text-xs whitespace-nowrap text-muted-foreground"
    >
      <span className={cn("size-2 rounded-full", DOTS[status])} aria-hidden />
      {label}
    </span>
  );
}

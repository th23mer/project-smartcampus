/** Résultat d'une action : succès (annoncé poliment) ou erreur (annoncée tout de suite). */
import { AlertCircle, CheckCircle2 } from "lucide-react";
import { cn } from "@/lib/utils";

export interface NoticeContent {
  tone: "success" | "error";
  text: string;
}

export function Notice({ notice }: { notice: NoticeContent | null }) {
  if (!notice) return null;
  const Icon = notice.tone === "error" ? AlertCircle : CheckCircle2;
  return (
    <p
      role={notice.tone === "error" ? "alert" : "status"}
      className={cn(
        "flex items-start gap-2 rounded-md border px-4 py-3 text-sm animate-in fade-in slide-in-from-top-1 motion-reduce:animate-none",
        notice.tone === "error" ? "border-red-400 text-red-700 dark:text-red-400" : "border-emerald-500",
      )}
    >
      <Icon className={cn("mt-0.5 size-4 shrink-0", notice.tone === "success" && "text-emerald-600")} aria-hidden />
      <span>{notice.text}</span>
    </p>
  );
}

import type { Metadata } from "next";
import { Preregistrations } from "@/components/candidate/preregistrations";

export const metadata: Metadata = { title: "Pré-inscription" };

export default function Page() {
  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Pré-inscription</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Prépare ton dossier, relis-le et soumets-le. La décision revient toujours au responsable de la formation.
        </p>
      </div>
      <Preregistrations />
    </div>
  );
}

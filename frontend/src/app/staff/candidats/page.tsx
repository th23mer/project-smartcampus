import type { Metadata } from "next";
import { Candidates } from "@/components/staff/candidates/candidates";

export const metadata: Metadata = { title: "Suivi des candidats" };

export default function Page() {
  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Suivi des candidats</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Pré-inscriptions, test et rendez-vous de votre périmètre. Ouvrez une ligne pour lire la fiche.
        </p>
      </div>
      <Candidates />
    </div>
  );
}

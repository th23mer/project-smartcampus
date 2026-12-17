import type { Metadata } from "next";
import { PlaceholderPage } from "@/components/app/placeholder-page";
import { ConsentsCard } from "@/components/candidate/consents-card";

export const metadata: Metadata = { title: "Mon profil" };

export default function Page() {
  return (
    <div className="space-y-6">
    <PlaceholderPage
      title="Mon profil"
      description="Les informations que l’assistant a comprises, avec leur provenance. Je peux les corriger."
      blocks={[
        { title: "Baccalauréat", description: "Série, année, moyenne, notes par matière.", owner: "SA-13" },
        { title: "Objectifs et contraintes", description: "Matières préférées, métier visé, budget, préférence pratique ou théorique.", owner: "F3" },
        { title: "Provenance des champs", description: "Pour chaque fait : saisi par moi ou extrait de la conversation (à confirmer).", owner: "SA-13" },
        { title: "Consentements (autres)", description: "Traitement des données, rattachement de la conversation.", owner: "E3" },
      ]}
    />
    <div className="mx-auto max-w-5xl">
      <ConsentsCard />
    </div>
    </div>
  );
}

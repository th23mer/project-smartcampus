import type { Metadata } from "next";
import { PlaceholderPage } from "@/components/app/placeholder-page";

export const metadata: Metadata = { title: "Catalogue" };

export default function Page() {
  return (
    <PlaceholderPage
      title="Catalogue"
      description="Formations, conditions d’admission, frais et passerelles, avec publication directe par le responsable (une seule personne)."
      blocks={[
        { title: "Formations et spécialités", description: "Brouillon → publié → archivé ; validité datée.", owner: "SA-12" },
        { title: "Frais par année universitaire", description: "Une grille officielle par année (D-A).", owner: "SA-12" },
        { title: "Conditions d’admission", description: "Par année universitaire (D-I).", owner: "SA-12" },
        { title: "Publication directe", description: "Le responsable publie lui-même son brouillon ; l’admin ne publie jamais.", owner: "SA-21" },
      ]}
    />
  );
}

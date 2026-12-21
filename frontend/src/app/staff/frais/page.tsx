import type { Metadata } from "next";
import { FeesPage } from "@/components/staff/fees-page";

export const metadata: Metadata = { title: "Frais de scolarité" };

export default function Page() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Frais de scolarité</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Saisir, importer et publier les frais. L&apos;assistant ne donne que les frais publiés et valables à la date du
          jour.
        </p>
      </div>
      <FeesPage />
    </div>
  );
}

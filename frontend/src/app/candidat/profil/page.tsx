import type { Metadata } from "next";
import { ProfilePage } from "@/components/candidate/profile-page";

export const metadata: Metadata = { title: "Mon profil" };

export default function Page() {
  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Mon profil</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Ces informations servent à te proposer une orientation et à préparer ta pré-inscription.
        </p>
      </div>
      <ProfilePage />
    </div>
  );
}

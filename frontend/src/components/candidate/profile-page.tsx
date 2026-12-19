"use client";

/**
 * Contenu de la page « Mon profil ». La clé par compte remet tout à zéro si un autre candidat se
 * connecte : Next.js garde l'état des pages cachées.
 */
import { useAuth } from "@/lib/auth/use-auth";
import { ConsentsCard } from "./consents-card";
import { ProfileForm } from "./profile-form";

export function ProfilePage() {
  const { user } = useAuth();
  if (!user) return null;
  return (
    <div key={user.id} className="space-y-6">
      <ProfileForm userId={user.id} />
      <ConsentsCard />
    </div>
  );
}

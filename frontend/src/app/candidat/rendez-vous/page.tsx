import type { Metadata } from "next";
import { Appointments } from "@/components/candidate/appointments/appointments";

export const metadata: Metadata = { title: "Rendez-vous" };

export default function Page() {
  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Rendez-vous</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Réserve un créneau, confirme ta présence et retrouve tes rendez-vous.
        </p>
      </div>
      <Appointments />
    </div>
  );
}

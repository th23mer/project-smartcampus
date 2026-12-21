import type { Metadata } from "next";
import { QcmReports } from "@/components/staff/qcm-reports";

export const metadata: Metadata = { title: "Rapports de test" };

export default function Page() {
  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Rapports de test</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Lisez le rapport puis validez-le : le candidat pourra alors réserver son entretien. Le test
          n&apos;est pas éliminatoire.
        </p>
      </div>
      <QcmReports />
    </div>
  );
}

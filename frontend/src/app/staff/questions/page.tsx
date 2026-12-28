import type { Metadata } from "next";
import { QcmBank } from "@/components/staff/qcm-bank/qcm-bank";

export const metadata: Metadata = { title: "Questions du test" };

export default function Page() {
  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Questions du test</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Définissez les critères de notation, puis relisez les questions. Seules les questions validées sont posées aux
          candidats.
        </p>
      </div>
      <QcmBank />
    </div>
  );
}

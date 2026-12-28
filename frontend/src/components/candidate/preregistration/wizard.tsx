"use client";

/** Formulaire de pré-inscription (SA-89) : formation, parcours, pièces, récapitulatif, soumission. */
import { useCallback, useState } from "react";
import { ArrowLeft, ArrowRight, X } from "lucide-react";
import { PreregistrationDocuments } from "@/components/candidate/preregistration-documents";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { getPreregistration, type Preregistration } from "@/lib/api/preregistrations";
import { ChoiceForm } from "./choice-form";
import { ProgrammePicker } from "./programme-picker";
import { Recap } from "./recap";
import { Stepper } from "./stepper";

const STEPS = ["Formation", "Parcours", "Pièces", "Récapitulatif"] as const;
const [PROGRAMME, CHOICE, DOCUMENTS, RECAP] = [0, 1, 2, 3];

export function PreregistrationWizard({
  initial,
  onOpenExisting,
  onSubmitted,
  onClose,
}: {
  /** Brouillon à reprendre, ou `null` pour un nouveau dossier. */
  initial: Preregistration | null;
  onOpenExisting: (id: string) => void;
  onSubmitted: (row: Preregistration) => void;
  onClose: () => void;
}) {
  const [row, setRow] = useState(initial);
  const [programmeId, setProgrammeId] = useState<string | null>(initial?.programme.id ?? null);
  const [step, setStep] = useState(initial ? (initial.completeness?.complete ? RECAP : DOCUMENTS) : PROGRAMME);
  const rowId = row?.id;

  const refresh = useCallback(async () => {
    if (rowId) setRow(await getPreregistration(rowId));
  }, [rowId]);

  // La formation d'un brouillon est fixe : pour en changer, on crée un autre dossier.
  const canOpen = (i: number) => (row ? i !== PROGRAMME : i === PROGRAMME || (i === CHOICE && programmeId !== null));

  return (
    <Card>
      <CardContent className="space-y-6">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <Stepper steps={STEPS} current={step} canOpen={canOpen} onOpen={setStep} />
          </div>
          <Button size="icon-sm" variant="ghost" aria-label="Fermer le formulaire" onClick={onClose}>
            <X />
          </Button>
        </div>
        <div
          key={step}
          className="animate-in fade-in slide-in-from-bottom-2 duration-300 motion-reduce:animate-none"
        >
          {step === PROGRAMME && (
            <div className="space-y-4">
              <h2 className="text-lg font-semibold">Quelle formation vises-tu ?</h2>
              <ProgrammePicker
                selected={programmeId}
                onSelect={(p) => {
                  setProgrammeId(p.id);
                  setStep(CHOICE);
                }}
              />
            </div>
          )}
          {step === CHOICE && programmeId && (
            <ChoiceForm
              programmeId={programmeId}
              row={row}
              onBack={row ? null : () => setStep(PROGRAMME)}
              onSaved={(saved) => {
                setRow(saved);
                setStep(DOCUMENTS);
              }}
              onOpenExisting={onOpenExisting}
            />
          )}
          {step === DOCUMENTS && row && (
            <div className="space-y-6 text-sm">
              <div>
                <h2 className="text-lg font-semibold">Tes pièces</h2>
                <p className="text-muted-foreground">
                  Ton brouillon est enregistré : tu peux t&apos;arrêter ici et reprendre plus tard.
                </p>
              </div>
              <PreregistrationDocuments preregistrationId={row.id} editable onChange={refresh} />
              <div className="flex flex-wrap justify-between gap-2">
                <Button variant="ghost" onClick={() => setStep(CHOICE)}>
                  <ArrowLeft /> Parcours
                </Button>
                <Button onClick={() => setStep(RECAP)}>
                  Voir le récapitulatif <ArrowRight />
                </Button>
              </div>
            </div>
          )}
          {step === RECAP && row && (
            <Recap
              preregistrationId={row.id}
              onEdit={(target) => setStep(target === "choice" ? CHOICE : DOCUMENTS)}
              onSubmitted={onSubmitted}
            />
          )}
        </div>
      </CardContent>
    </Card>
  );
}

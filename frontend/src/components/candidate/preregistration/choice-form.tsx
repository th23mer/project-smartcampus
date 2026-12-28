"use client";

/** Année universitaire, année d'entrée, spécialité et accords. Enregistre un **brouillon**. */
import { useEffect, useState } from "react";
import { ArrowLeft, ArrowRight, Info, Loader2 } from "lucide-react";
import { Loading } from "@/components/app/loading";
import { Notice } from "@/components/app/notice";
import { FormField } from "@/components/candidate/form-field";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { ApiError, apiErrorFromException, userMessage } from "@/lib/api/errors";
import {
  createPreregistration,
  updatePreregistration,
  type Preregistration,
} from "@/lib/api/preregistrations";
import {
  getProgramme,
  listAcademicYears,
  listConditions,
  type AdmissionCondition,
  type ProgrammeDetail,
} from "@/lib/api/programmes";

const message = (err: unknown) => userMessage(apiErrorFromException(err));
const entryLabel = (level: number) => (level === 1 ? "1re année" : `${level}e année`);

export function ChoiceForm({
  programmeId,
  row,
  onBack,
  onSaved,
  onOpenExisting,
}: {
  programmeId: string;
  /** Brouillon à modifier, ou `null` pour le créer. */
  row: Preregistration | null;
  onBack: (() => void) | null;
  onSaved: (row: Preregistration) => void;
  onOpenExisting: (id: string) => void;
}) {
  const [programme, setProgramme] = useState<ProgrammeDetail | null>(null);
  const [years, setYears] = useState<string[]>([]);
  const [year, setYear] = useState(row?.academic_year ?? "");
  /** Conditions de `year` ; l'année est gardée avec elles pour ignorer celles d'une autre. */
  const [published, setPublished] = useState<{ year: string; items: AdmissionCondition[] } | null>(null);
  const [level, setLevel] = useState(row?.entry_level ?? 1);
  const [speciality, setSpeciality] = useState(row?.speciality_id ?? "");
  const [processing, setProcessing] = useState(false);
  const [email, setEmail] = useState(row?.consents.contact_by_email ?? false);
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [existingId, setExistingId] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    Promise.all([getProgramme(programmeId), listAcademicYears(programmeId)]).then(
      ([found, open]) => {
        if (!current) return;
        setProgramme(found);
        setYears(open);
        if (open.length === 1) setYear((y) => y || open[0]);
      },
      (err) => current && setError(message(err)),
    );
    return () => {
      current = false;
    };
  }, [programmeId]);

  useEffect(() => {
    if (!year) return;
    let current = true;
    listConditions(programmeId, year).then(
      (items) => current && setPublished({ year, items }),
      (err) => current && setError(message(err)),
    );
    return () => {
      current = false;
    };
  }, [programmeId, year]);

  if (!programme) return error ? <Notice notice={{ tone: "error", text: error }} /> : <Loading />;
  if (years.length === 0) {
    return (
      <div className="space-y-4">
        <p className="rounded-md border border-amber-500/50 bg-amber-500/10 px-4 py-3 text-sm">
          Les pré-inscriptions ne sont pas encore ouvertes pour {programme.name}.
        </p>
        {onBack && (
          <Button variant="outline" onClick={onBack}>
            <ArrowLeft /> Choisir une autre formation
          </Button>
        )}
      </div>
    );
  }

  const conditions = published?.year === year ? published.items : [];
  const levels = [...new Set([...conditions.map((c) => c.entry_level), level])].sort((a, b) => a - b);
  const relevant = conditions.filter(
    (c) => c.entry_level === level && (c.speciality_id === null || c.speciality_id === speciality),
  );
  const errors = {
    year: year ? undefined : "Choisis l'année universitaire.",
    processing: row || processing ? undefined : "Sans cet accord, le dossier ne peut pas être créé.",
  };

  async function save() {
    setShowErrors(true);
    if (errors.year || errors.processing) return;
    setBusy(true);
    setError(null);
    setExistingId(null);
    const choice = { academic_year: year, entry_level: level, speciality_id: speciality || null };
    try {
      if (row) {
        const emailChanged = email !== (row.consents.contact_by_email ?? false);
        onSaved(
          await updatePreregistration(row.id, {
            ...choice,
            ...(emailChanged ? { consents: { contact_by_email: email } } : {}),
          }),
        );
      } else {
        onSaved(await createPreregistration(programmeId, choice, { data_processing: true, contact_by_email: email }));
      }
    } catch (err) {
      setError(message(err));
      if (err instanceof ApiError && err.code === "DUPLICATE_PREREGISTRATION" && !Array.isArray(err.details)) {
        const id = err.details?.existing_preregistration_id;
        if (typeof id === "string") setExistingId(id);
      }
      setBusy(false);
    }
  }

  return (
    <form
      noValidate
      className="space-y-6"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <div>
        <h2 className="text-lg font-semibold">{programme.name}</h2>
        <p className="text-sm text-muted-foreground">{programme.institution}</p>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField
          name="annee"
          label="Année universitaire"
          required
          error={showErrors ? errors.year : undefined}
        >
          {(props) => (
            <Select {...props} value={year} onChange={(e) => setYear(e.target.value)}>
              {!year && <option value="">Choisir…</option>}
              {[...new Set([...years, ...(row ? [row.academic_year] : [])])].map((y) => (
                <option key={y}>{y}</option>
              ))}
            </Select>
          )}
        </FormField>
        <FormField name="entree" label="Année d'entrée" required hint="Années dont les conditions sont publiées.">
          {(props) => (
            <Select {...props} value={level} onChange={(e) => setLevel(Number(e.target.value))}>
              {levels.map((l) => (
                <option key={l} value={l}>
                  {entryLabel(l)}
                </option>
              ))}
            </Select>
          )}
        </FormField>
        {programme.specialities.length > 0 && (
          <FormField
            name="specialite"
            label="Spécialité"
            className="sm:col-span-2"
            hint="Facultatif : tu peux décider plus tard."
          >
            {(props) => (
              <Select {...props} value={speciality} onChange={(e) => setSpeciality(e.target.value)}>
                <option value="">Je ne sais pas encore</option>
                {programme.specialities.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </Select>
            )}
          </FormField>
        )}
      </div>

      {relevant.length > 0 && (
        <div className="space-y-2 rounded-lg border bg-muted/40 p-4 text-sm">
          <p className="flex items-center gap-2 font-medium">
            <Info className="size-4 text-sky-600" aria-hidden /> Conditions publiées
          </p>
          <ul className="space-y-1 text-muted-foreground">
            {relevant.map((c) => (
              <li key={c.id}>{c.label}</li>
            ))}
          </ul>
        </div>
      )}

      <fieldset className="space-y-3">
        <legend className="mb-2 text-sm font-medium">Tes accords</legend>
        {!row && (
          <div>
            <label className="flex cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm transition-colors hover:bg-accent/50 has-checked:border-sky-600">
              <input
                type="checkbox"
                className="mt-0.5 size-4 accent-sky-600"
                checked={processing}
                aria-invalid={showErrors && errors.processing ? true : undefined}
                aria-describedby={showErrors && errors.processing ? "accord-erreur" : undefined}
                onChange={(e) => setProcessing(e.target.checked)}
              />
              <span>
                J&apos;accepte que mes données servent à étudier ma pré-inscription.{" "}
                <span className="text-muted-foreground">(obligatoire)</span>
              </span>
            </label>
            {showErrors && errors.processing && (
              <p id="accord-erreur" className="mt-1 text-xs text-red-700 dark:text-red-400">
                {errors.processing}
              </p>
            )}
          </div>
        )}
        <label className="flex cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm transition-colors hover:bg-accent/50 has-checked:border-sky-600">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-sky-600"
            checked={email}
            onChange={(e) => setEmail(e.target.checked)}
          />
          <span>
            J&apos;accepte d&apos;être contacté par e-mail au sujet de ce dossier.{" "}
            <span className="text-muted-foreground">(facultatif)</span>
          </span>
        </label>
      </fieldset>

      {error && <Notice notice={{ tone: "error", text: error }} />}
      {existingId && (
        <Button type="button" variant="outline" onClick={() => onOpenExisting(existingId)}>
          Ouvrir mon dossier existant
        </Button>
      )}
      <div className="flex flex-wrap justify-between gap-2">
        {onBack ? (
          <Button type="button" variant="ghost" onClick={onBack}>
            <ArrowLeft /> Formation
          </Button>
        ) : (
          <span />
        )}
        <Button type="submit" disabled={busy}>
          {busy && <Loader2 className="animate-spin" />}
          {row ? "Enregistrer et continuer" : "Créer mon brouillon"} <ArrowRight />
        </Button>
      </div>
    </form>
  );
}

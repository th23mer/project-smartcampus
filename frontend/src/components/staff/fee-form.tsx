"use client";

/** Création ou modification d'une grille de frais (brouillon). */
import { useState, type FormEvent } from "react";
import { FormField } from "@/components/candidate/form-field";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import { createFee, updateFee, type FeeSchedule, type ProgrammeOption, type SpecialityOption } from "@/lib/api/fees";
import {
  CATEGORY_LABELS,
  EMPTY_FEE,
  computeTotals,
  feeApiErrors,
  formatMoney,
  fromFee,
  toAmount,
  toFeeBody,
  validateFee,
  type FeeErrors,
  type FeeForm as FormValues,
} from "@/lib/fees/form";

export function FeeForm({
  fee,
  programmes,
  specialities,
  onSaved,
  onCancel,
}: {
  /** Brouillon à modifier ; `null` : nouvelle grille. */
  fee: FeeSchedule | null;
  programmes: ProgrammeOption[];
  specialities: SpecialityOption[];
  onSaved: (fee: FeeSchedule) => void;
  onCancel: () => void;
}) {
  const [form, setForm] = useState<FormValues>(() => (fee ? fromFee(fee) : EMPTY_FEE));
  const [errors, setErrors] = useState<FeeErrors>({});
  const [message, setMessage] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const programme = programmes.find((p) => p.id === form.programme_id);
  const totals = computeTotals(form);
  const money = (millimes: number) => formatMoney({ amount: toAmount(millimes), currency: form.currency.toUpperCase() });

  function set(patch: Partial<FormValues>) {
    setForm((f) => ({ ...f, ...patch }));
    setMessage(null);
    setErrors((all) => Object.fromEntries(Object.entries(all).filter(([key]) => !(key in patch))));
  }
  const text = (name: Exclude<keyof FormValues, "student_category" | "tuition_mode">) => ({
    value: form[name],
    onChange: (e: { target: { value: string } }) => set({ [name]: e.target.value }),
  });

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (saving) return;
    const found = validateFee(form);
    setErrors(found);
    if (Object.keys(found).length) {
      setMessage("Des champs sont à corriger. Rien n'a été enregistré.");
      return;
    }
    setSaving(true);
    setMessage(null);
    try {
      const body = toFeeBody(form);
      onSaved(fee ? await updateFee(fee, body) : await createFee(form.programme_id, body));
    } catch (raw) {
      const err = apiErrorFromException(raw);
      const { fields, unplaced } = feeApiErrors(err.status === 422 ? err.validationIssues : []);
      setErrors(fields);
      setMessage(["Rien n'a été enregistré.", userMessage(err), ...unplaced].join(" "));
      setSaving(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>{fee ? "Modifier le brouillon" : "Nouvelle grille de frais"}</h2>
        </CardTitle>
        <CardDescription>
          Enregistrée en brouillon : les candidats et l&apos;assistant ne la voient qu&apos;après publication.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={onSubmit} noValidate aria-busy={saving}>
          <fieldset disabled={saving} className="min-w-0 space-y-5">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              <FormField
                name="programme_id"
                label="Formation"
                required
                error={errors.programme_id}
                hint={fee ? "Pour une autre formation, créer une autre grille." : undefined}
                className="sm:col-span-2"
              >
                {(p) => (
                  <Select
                    {...p}
                    disabled={fee !== null}
                    value={form.programme_id}
                    onChange={(e) => set({ programme_id: e.target.value, speciality_id: "", study_year: "" })}
                  >
                    <option value="">Choisir…</option>
                    {programmes
                      .filter((o) => o.publication_status !== "archived" || o.id === form.programme_id)
                      .map((o) => (
                        <option key={o.id} value={o.id}>
                          {o.name_fr} ({o.code})
                        </option>
                      ))}
                  </Select>
                )}
              </FormField>
              <FormField name="academic_year" label="Année universitaire" required error={errors.academic_year}>
                {(p) => <Input {...p} placeholder="2026-2027" {...text("academic_year")} />}
              </FormField>
              <FormField name="speciality_id" label="Spécialité" error={errors.speciality_id}>
                {(p) => (
                  <Select {...p} {...text("speciality_id")}>
                    <option value="">Toutes</option>
                    {specialities
                      .filter((s) => s.programme_id === form.programme_id)
                      .filter((s) => s.publication_status !== "archived" || s.id === form.speciality_id)
                      .map((s) => (
                        <option key={s.id} value={s.id}>
                          {s.name_fr}
                        </option>
                      ))}
                  </Select>
                )}
              </FormField>
              <FormField name="study_year" label="Année d'études" error={errors.study_year}>
                {(p) => (
                  <Select {...p} {...text("study_year")}>
                    <option value="">Toutes</option>
                    {Array.from({ length: programme?.duration_years ?? 0 }, (_, i) => String(i + 1)).map((y) => (
                      <option key={y} value={y}>
                        Année {y}
                      </option>
                    ))}
                  </Select>
                )}
              </FormField>
              <FormField name="student_category" label="Catégorie">
                {(p) => (
                  <Select
                    {...p}
                    value={form.student_category}
                    onChange={(e) => set({ student_category: e.target.value as FormValues["student_category"] })}
                  >
                    {Object.entries(CATEGORY_LABELS).map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </Select>
                )}
              </FormField>
            </div>

            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              <FormField name="currency" label="Devise" required error={errors.currency} hint="Pour tous les montants.">
                {(p) => <Input {...p} maxLength={3} {...text("currency")} />}
              </FormField>
              <FormField name="registration" label="Frais d'inscription" required error={errors.registration}>
                {(p) => <Input {...p} inputMode="decimal" {...text("registration")} />}
              </FormField>
              <FormField name="tuition_mode" label="Scolarité donnée">
                {(p) => (
                  <Select
                    {...p}
                    value={form.tuition_mode}
                    onChange={(e) => set({ tuition_mode: e.target.value as FormValues["tuition_mode"] })}
                  >
                    <option value="year">par an</option>
                    <option value="month">par mois</option>
                  </Select>
                )}
              </FormField>
              {form.tuition_mode === "year" ? (
                <FormField name="tuition_year" label="Scolarité par an" required error={errors.tuition_year}>
                  {(p) => <Input {...p} inputMode="decimal" {...text("tuition_year")} />}
                </FormField>
              ) : (
                <>
                  <FormField name="tuition_month" label="Scolarité par mois" required error={errors.tuition_month}>
                    {(p) => <Input {...p} inputMode="decimal" {...text("tuition_month")} />}
                  </FormField>
                  <FormField name="months" label="Nombre de mois payés par an" required error={errors.months}>
                    {(p) => <Input {...p} inputMode="numeric" {...text("months")} />}
                  </FormField>
                </>
              )}
              <FormField name="other" label="Autres frais" error={errors.other}>
                {(p) => <Input {...p} inputMode="decimal" {...text("other")} />}
              </FormField>
              <FormField name="other_label" label="Objet des autres frais" error={errors.other_label}>
                {(p) => <Input {...p} maxLength={500} {...text("other_label")} />}
              </FormField>
            </div>

            <p className="rounded-md border bg-muted/40 px-4 py-3 text-sm" aria-live="polite">
              {totals ? (
                <>
                  Scolarité par an : <strong>{money(totals.tuition)}</strong> · Total par an :{" "}
                  <strong>{money(totals.total)}</strong>
                </>
              ) : (
                "Le total par an s'affiche quand les montants sont remplis."
              )}
            </p>

            <div className="grid gap-4 sm:grid-cols-2">
              <FormField
                name="valid_from"
                label="Valable à partir du"
                error={errors.valid_from}
                hint="Obligatoire pour publier. L'assistant donne ce prix à partir de cette date."
              >
                {(p) => <Input {...p} type="date" className="dark:[color-scheme:dark]" {...text("valid_from")} />}
              </FormField>
              <FormField
                name="valid_to"
                label="Valable jusqu'au"
                error={errors.valid_to}
                hint="Ce jour n'est pas compris. Vide : sans fin."
              >
                {(p) => <Input {...p} type="date" className="dark:[color-scheme:dark]" {...text("valid_to")} />}
              </FormField>
            </div>
            <FormField name="notes" label="Remarque" error={errors.notes} hint="Visible par les candidats après publication.">
              {(p) => <Textarea {...p} maxLength={4000} {...text("notes")} />}
            </FormField>

            {message && (
              <p role="alert" className="text-sm text-red-700 dark:text-red-400">
                {message}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <Button type="submit">{saving ? "Enregistrement…" : "Enregistrer le brouillon"}</Button>
              <Button type="button" variant="outline" onClick={onCancel}>
                Annuler
              </Button>
            </div>
          </fieldset>
        </form>
      </CardContent>
    </Card>
  );
}

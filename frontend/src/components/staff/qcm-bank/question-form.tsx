"use client";

/** Création ou correction d'un brouillon. Une question validée ne se corrige plus : elle se retire. */
import { useState } from "react";
import { Loader2, Plus, Trash2 } from "lucide-react";
import { Segmented } from "@/components/app/segmented";
import { FormField } from "@/components/candidate/form-field";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import type { QcmQuestion, QuestionBody } from "@/lib/api/qcm-bank";
import {
  DIFFICULTY_LABELS,
  EMPTY_QUESTION,
  fromQuestion,
  OPTION_KEYS,
  toQuestionBody,
  validateQuestionForm,
  type QuestionErrors,
  type QuestionForm as Form,
} from "@/lib/qcm/bank";

export function QuestionForm({
  question,
  criteria,
  onSave,
  onCancel,
}: {
  question: QcmQuestion | null;
  criteria: { key: string; label: string }[];
  /** Enregistre ; une erreur levée est affichée ici et la saisie est gardée. */
  onSave: (body: QuestionBody) => Promise<void>;
  onCancel: () => void;
}) {
  const [form, setForm] = useState<Form>(() => (question ? fromQuestion(question) : EMPTY_QUESTION));
  const [errors, setErrors] = useState<QuestionErrors>({});
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const set = (patch: Partial<Form>) => setForm((f) => ({ ...f, ...patch }));

  async function save() {
    const found = validateQuestionForm(form);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    setBusy(true);
    setFailure(null);
    try {
      await onSave(toQuestionBody(form));
    } catch (err) {
      setFailure(userMessage(apiErrorFromException(err)));
      setBusy(false);
    }
  }

  function removeOption(index: number) {
    set({
      options: form.options.filter((_, i) => i !== index),
      correct: form.correct === index ? 0 : form.correct > index ? form.correct - 1 : form.correct,
    });
  }

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <Segmented
        label="Type de question"
        value={form.question_type}
        onChange={(question_type) => set({ question_type })}
        options={[
          { value: "choice", label: "Choix unique" },
          { value: "open", label: "Réponse libre" },
        ]}
      />
      <FormField name="question.stem" label="Énoncé" required error={errors.stem}>
        {(p) => <Textarea {...p} rows={3} maxLength={2000} value={form.stem} onChange={(e) => set({ stem: e.target.value })} />}
      </FormField>
      <div className="grid gap-4 sm:grid-cols-3">
        <FormField name="question.topic" label="Thème" required error={errors.topic}>
          {(p) => <Input {...p} maxLength={100} value={form.topic} onChange={(e) => set({ topic: e.target.value })} />}
        </FormField>
        <FormField name="question.criterion" label="Critère" required error={errors.criterion_key}>
          {(p) => (
            <Select {...p} value={form.criterion_key} onChange={(e) => set({ criterion_key: e.target.value })}>
              <option value="">Choisir…</option>
              {criteria.map((c) => (
                <option key={c.key} value={c.key}>
                  {c.label}
                </option>
              ))}
            </Select>
          )}
        </FormField>
        <FormField name="question.difficulty" label="Difficulté" required>
          {(p) => (
            <Select {...p} value={form.difficulty} onChange={(e) => set({ difficulty: Number(e.target.value) })}>
              {DIFFICULTY_LABELS.map((label, i) => (
                <option key={label} value={i + 1}>
                  {i + 1} · {label}
                </option>
              ))}
            </Select>
          )}
        </FormField>
      </div>

      {form.question_type === "choice" ? (
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Choix : cocher la bonne réponse</legend>
          {form.options.map((text, i) => (
            <div key={OPTION_KEYS[i]} className="flex items-center gap-2">
              <input
                type="radio"
                name="bonne-reponse"
                className="size-4 accent-emerald-600"
                aria-label={`${OPTION_KEYS[i]} est la bonne réponse`}
                checked={form.correct === i}
                onChange={() => set({ correct: i })}
              />
              <span className="w-4 text-sm font-medium">{OPTION_KEYS[i]}</span>
              <Input
                aria-label={`Texte du choix ${OPTION_KEYS[i]}`}
                maxLength={500}
                value={text}
                onChange={(e) => set({ options: form.options.map((o, n) => (n === i ? e.target.value : o)) })}
              />
              <Button
                type="button"
                size="icon-sm"
                variant="ghost"
                aria-label={`Retirer le choix ${OPTION_KEYS[i]}`}
                disabled={form.options.length <= 2}
                onClick={() => removeOption(i)}
              >
                <Trash2 />
              </Button>
            </div>
          ))}
          {form.options.length < OPTION_KEYS.length && (
            <Button type="button" size="sm" variant="outline" onClick={() => set({ options: [...form.options, ""] })}>
              <Plus /> Ajouter un choix
            </Button>
          )}
          {errors.options && <p className="text-xs text-red-700 dark:text-red-400">{errors.options}</p>}
        </fieldset>
      ) : (
        <FormField name="question.expected" label="Éléments attendus" required hint="Un élément par ligne." error={errors.expected}>
          {(p) => <Textarea {...p} rows={4} value={form.expected} onChange={(e) => set({ expected: e.target.value })} />}
        </FormField>
      )}

      <FormField name="question.explanation" label="Explication" hint="Visible par le staff seulement.">
        {(p) => (
          <Textarea {...p} rows={2} maxLength={2000} value={form.explanation} onChange={(e) => set({ explanation: e.target.value })} />
        )}
      </FormField>
      {failure && (
        <p role="alert" className="text-sm text-red-700 dark:text-red-400">
          {failure}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="ghost" disabled={busy} onClick={onCancel}>
          Annuler
        </Button>
        <Button type="submit" disabled={busy}>
          {busy && <Loader2 className="animate-spin" />} Enregistrer le brouillon
        </Button>
      </div>
    </form>
  );
}

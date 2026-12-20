"use client";

/**
 * Formulaire « Mon profil » du candidat, relié à `GET` et `PUT /candidates/me/profile`.
 *
 * - le `PUT` remplace tout ce qui est déclaré : le formulaire recharge et renvoie donc tout ;
 * - si le profil ne peut pas être lu, aucun formulaire vide n'est proposé (il effacerait tout) ;
 * - rien n'est annoncé « enregistré » avant la réponse du serveur, dont on affiche la date ;
 * - une saisie non enregistrée est gardée en mémoire (`lib/profile/draft.ts`) : elle revient après
 *   une session expirée ou le bouton « Précédent ».
 */
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Loader2, Plus, RotateCcw, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { getMyProfile, saveMyProfile, type CandidateProfile } from "@/lib/api/candidate-profile";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import {
  BAC_SECTION_LABELS,
  BAC_SUBJECT_LABELS,
  CANDIDATE_TYPE_LABELS,
  OBTAINED_DIPLOMA_LABELS,
} from "@/lib/api/profile-options";
import { dropDraft, keepDraft, readDraft } from "@/lib/profile/draft";
import {
  CITY_MAX,
  EMPTY_FORM,
  GOALS_MAX,
  INTERESTS_MAX,
  LABEL_MAX,
  UNIVERSITY_YEARS_MAX,
  addInterest,
  apiFieldErrors,
  fromProfile,
  hasBac,
  localToday,
  officialRecords,
  sameForm,
  toBody,
  validateForm,
  type FieldErrors,
  type ProfileForm as FormValues,
} from "@/lib/profile/form";
import { FieldError, FormField, controlProps, fieldId } from "./form-field";
import { OfficialRecords } from "./official-records";

type Load = { status: "loading" } | { status: "failed"; message: string } | { status: "ready" };
type Notice = { tone: "success" | "info" | "error"; text: string };

const LEAVE_QUESTION = "Tes modifications ne sont pas enregistrées. Quitter la page sans les enregistrer ?";
const INCOMPLETE_DATE = "Date incomplète : indique le jour, le mois et l'année.";

const options = (labels: Record<string, string>) =>
  Object.entries(labels).map(([value, label]) => (
    <option key={value} value={value}>
      {label}
    </option>
  ));

function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString("fr-FR", { dateStyle: "long", timeStyle: "short" });
}

function Section({ title, description, children }: { title: string; description?: ReactNode; children: ReactNode }) {
  return (
    <Card role="group" aria-label={title}>
      <CardHeader>
        <CardTitle className="text-base">
          <h2>{title}</h2>
        </CardTitle>
        {description && <CardDescription>{description}</CardDescription>}
      </CardHeader>
      <CardContent className="space-y-4">{children}</CardContent>
    </Card>
  );
}

export function ProfileForm({ userId }: { userId: string }) {
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [profile, setProfile] = useState<CandidateProfile | null>(null);
  const [form, setForm] = useState<FormValues>(EMPTY_FORM);
  const [baseline, setBaseline] = useState<FormValues>(EMPTY_FORM);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [notice, setNotice] = useState<Notice | null>(null);
  const [saving, setSaving] = useState(false);

  const formRef = useRef<HTMLFormElement>(null);
  const savingRef = useRef(false);
  const dirtyRef = useRef(false);
  /** Change à chaque lecture ou enregistrement : une réponse plus ancienne est ignorée. */
  const versionRef = useRef(0);
  /** Élément à focaliser après le prochain rendu (sélecteur CSS). */
  const focusRef = useRef<string | null>(null);

  const dirty = load.status === "ready" && !sameForm(form, baseline);

  const reload = useCallback(
    async () => {
      const version = ++versionRef.current;
      const isCurrent = () => version === versionRef.current && !dirtyRef.current;
      try {
        const found = await getMyProfile();
        if (!isCurrent()) return;
        const server = fromProfile(found);
        const draft = readDraft(userId);
        const restored = draft !== null && !sameForm(draft, server);
        setProfile(found);
        setBaseline(server);
        setForm(restored ? draft : server);
        setErrors({});
        setNotice(restored ? { tone: "info", text: "Ta saisie non enregistrée a été retrouvée. Pense à l'enregistrer." } : null);
        setLoad({ status: "ready" });
      } catch (err) {
        if (isCurrent()) setLoad({ status: "failed", message: userMessage(apiErrorFromException(err)) });
      }
    },
    [userId],
  );

  // Au montage, et à chaque retour sur la page (Next.js garde les pages cachées) ; une saisie en
  // cours ou un enregistrement en cours n'est jamais écrasé.
  useEffect(() => {
    if (dirtyRef.current || savingRef.current) return;
    void reload();
  }, [reload]);

  useEffect(() => {
    dirtyRef.current = dirty;
    if (load.status !== "ready") return;
    if (dirty) keepDraft(userId, form);
    else dropDraft(userId);
  }, [dirty, form, load.status, userId]);

  useEffect(() => {
    if (!focusRef.current) return;
    document.querySelector<HTMLElement>(focusRef.current)?.focus();
    focusRef.current = null;
  });

  // Sortie avec des modifications : rechargement ou fermeture (navigateur), puis liens internes.
  // Le bouton « Précédent » ne peut pas être bloqué proprement : la saisie reste en mémoire.
  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (dirtyRef.current) e.preventDefault();
    };
    const onClick = (e: MouseEvent) => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const link = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>("a[href]") : null;
      if (!link || link.target === "_blank" || link.pathname === window.location.pathname) return;
      if (window.confirm(LEAVE_QUESTION)) {
        dirtyRef.current = false;
        dropDraft(userId);
        setForm(baseline);
        setErrors({});
        setNotice(null);
      } else {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    window.addEventListener("click", onClick, true);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      window.removeEventListener("click", onClick, true);
    };
  }, [dirty, baseline, userId]);

  /** Met à jour le formulaire et retire l'erreur du champ (et de ses sous-champs). */
  function update(patch: Partial<FormValues>, ...fields: string[]) {
    setForm((f) => ({ ...f, ...patch }));
    setErrors((all) =>
      Object.fromEntries(
        Object.entries(all).filter(([key]) => !fields.some((f) => key === f || key.startsWith(`${f}.`))),
      ),
    );
    if (notice?.tone !== "info") setNotice(null);
  }

  const setBac = (patch: Partial<FormValues["bac"]>, ...fields: string[]) =>
    update({ bac: { ...form.bac, ...patch } }, ...fields);
  const setDiploma = (patch: Partial<FormValues["higher_diploma"]>, ...fields: string[]) =>
    update({ higher_diploma: { ...form.higher_diploma, ...patch } }, ...fields);
  const setSubject = (i: number, patch: Partial<FormValues["bac"]["subjects"][number]>, field: string) =>
    setBac(
      { subjects: form.bac.subjects.map((s, j) => (j === i ? { ...s, ...patch } : s)) },
      `bac.subject_grades.${i}.${field}`,
    );
  const setYear = (i: number, patch: Partial<FormValues["university_years"][number]>, field: string) =>
    update(
      { university_years: form.university_years.map((y, j) => (j === i ? { ...y, ...patch } : y)) },
      `university_years.${i}.${field}`,
    );

  function commitInterest() {
    const interests = addInterest(form.interests, form.interest_draft);
    if (interests.length > INTERESTS_MAX) {
      setErrors((all) => ({ ...all, interests: `${INTERESTS_MAX} centres d'intérêt au plus.` }));
      return;
    }
    update({ interests, interest_draft: "" }, "interests");
    focusRef.current = `#${fieldId("interests")}`;
  }

  function showErrors(found: FieldErrors, text: string) {
    setErrors(found);
    setNotice({ tone: "error", text });
    focusRef.current = Object.keys(found).length ? '[data-profile-form] [aria-invalid="true"]' : "#profil-message";
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (savingRef.current) return;
    const found = validateForm(form);
    // Date à moitié tapée : le navigateur renvoie une valeur vide, elle serait effacée sans bruit.
    const birth = formRef.current?.querySelector<HTMLInputElement>(`#${fieldId("birth_date")}`);
    if (birth?.validity.badInput) found.birth_date = INCOMPLETE_DATE;
    const count = Object.keys(found).length;
    if (count) {
      showErrors(found, count === 1 ? "Un champ est à corriger. Rien n'a été enregistré." : `${count} champs sont à corriger. Rien n'a été enregistré.`);
      return;
    }

    savingRef.current = true;
    versionRef.current += 1;
    setSaving(true);
    setErrors({});
    setNotice(null);
    try {
      const saved = await saveMyProfile(toBody(form));
      const server = fromProfile(saved);
      dirtyRef.current = false;
      dropDraft(userId);
      setProfile(saved);
      setForm(server);
      setBaseline(server);
      setNotice({ tone: "success", text: `Profil enregistré le ${formatDateTime(saved.updated_at)}.` });
      focusRef.current = "#profil-message";
    } catch (raw) {
      const err = apiErrorFromException(raw);
      const { fields, unplaced } = apiFieldErrors(err.status === 422 ? err.validationIssues : [], form);
      if (err.status === 401) {
        showErrors({}, "Ta session a expiré : reconnecte-toi. Ta saisie est gardée tant que cet onglet reste ouvert.");
      } else if (Object.keys(fields).length && !unplaced) {
        showErrors(fields, "Le serveur a refusé certains champs. Rien n'a été enregistré.");
      } else {
        showErrors(fields, `Rien n'a été enregistré, ta saisie est toujours là. ${userMessage(err)}`);
      }
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }

  if (load.status === "loading") {
    return (
      <p className="flex items-center gap-2 py-8 text-sm text-muted-foreground" role="status">
        <Loader2 className="size-4 animate-spin" aria-hidden /> Chargement de ton profil…
      </p>
    );
  }
  if (load.status === "failed") {
    return (
      <Card>
        <CardContent className="space-y-3 text-sm">
          <p className="text-red-700 dark:text-red-400" role="alert">
            Ton profil n&apos;a pas pu être chargé. {load.message}
          </p>
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setLoad({ status: "loading" });
              void reload();
            }}
          >
            <RotateCcw /> Réessayer
          </Button>
        </CardContent>
      </Card>
    );
  }

  const bacRecords = officialRecords(profile, "bac");
  const yearRecords = officialRecords(profile, "university_year");
  const diplomaRecords = officialRecords(profile, "other_diploma");
  const { diploma } = form.higher_diploma;
  const obtained = diploma !== "" && diploma !== "none";
  const showYears =
    form.candidate_type === "transfer" ||
    form.candidate_type === "other" ||
    obtained ||
    form.university_years.length > 0 ||
    yearRecords.length > 0;
  const usedSubjects = new Set(form.bac.subjects.map((s) => s.key));
  const subjectsLeft = Object.keys(BAC_SUBJECT_LABELS).length > form.bac.subjects.length;

  return (
    <form ref={formRef} data-profile-form onSubmit={onSubmit} noValidate aria-busy={saving}>
      <fieldset disabled={saving} className="min-w-0 space-y-6">
        <legend className="sr-only">Mon profil</legend>

        {profile === null && (
          <p className="rounded-md border px-4 py-3 text-sm">
            Tu n&apos;as pas encore de profil. Remplis ce que tu connais : tu pourras compléter plus tard.
          </p>
        )}
        {profile?.profile_status === "ai_draft" && (
          <p className="rounded-md border border-amber-400 px-4 py-3 text-sm">
            Ces informations n&apos;ont pas encore été confirmées. Vérifie-les, puis enregistre.
          </p>
        )}

        <Section title="Ma situation">
          <fieldset
            role="radiogroup"
            aria-required="true"
            aria-describedby={errors.candidate_type ? `${fieldId("candidate_type")}-erreur` : undefined}
            className="space-y-2 text-sm"
          >
            <legend className="mb-2 font-medium">
              Où en es-tu ? <span className="font-normal text-muted-foreground">(obligatoire)</span>
            </legend>
            {Object.entries(CANDIDATE_TYPE_LABELS).map(([value, label], i) => (
              <label key={value} className="flex items-start gap-2">
                <input
                  type="radio"
                  name="candidate_type"
                  value={value}
                  className="mt-0.5 size-4 shrink-0"
                  checked={form.candidate_type === value}
                  aria-invalid={i === 0 && errors.candidate_type ? true : undefined}
                  onChange={() => update({ candidate_type: value as FormValues["candidate_type"] }, "candidate_type")}
                />
                <span>{label}</span>
              </label>
            ))}
            <FieldError name="candidate_type" error={errors.candidate_type} />
          </fieldset>
        </Section>

        <Section title="Informations de base">
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField
              name="birth_date"
              label="Date de naissance"
              hint="Demandée pour la pré-inscription."
              error={errors.birth_date}
            >
              {(p) => (
                <Input
                  {...p}
                  type="date"
                  autoComplete="bday"
                  max={localToday()}
                  className="dark:[color-scheme:dark]"
                  value={form.birth_date}
                  onChange={(e) => update({ birth_date: e.target.value }, "birth_date")}
                />
              )}
            </FormField>
            <FormField name="city" label="Ville" error={errors.city}>
              {(p) => (
                <Input
                  {...p}
                  autoComplete="address-level2"
                  maxLength={CITY_MAX}
                  value={form.city}
                  onChange={(e) => update({ city: e.target.value }, "city")}
                />
              )}
            </FormField>
          </div>
        </Section>

        <Section
          title="Baccalauréat"
          description="La série, l'année et la moyenne servent à l'orientation. Si tu n'as pas encore ta moyenne, laisse-la vide."
        >
          <OfficialRecords records={bacRecords} note="Ce bac passe avant celui que tu déclares." />
          <div className="grid gap-4 sm:grid-cols-3">
            <FormField name="bac.section" label="Série" required={hasBac(form)} error={errors["bac.section"]}>
              {(p) => (
                <Select
                  {...p}
                  value={form.bac.section}
                  onChange={(e) => setBac({ section: e.target.value as FormValues["bac"]["section"] }, "bac.section")}
                >
                  <option value="">Non renseignée</option>
                  {options(BAC_SECTION_LABELS)}
                </Select>
              )}
            </FormField>
            <FormField name="bac.year" label="Année" required={hasBac(form)} error={errors["bac.year"]}>
              {(p) => (
                <Input
                  {...p}
                  inputMode="numeric"
                  maxLength={4}
                  value={form.bac.year}
                  onChange={(e) => setBac({ year: e.target.value }, "bac.year")}
                />
              )}
            </FormField>
            <FormField name="bac.average" label="Moyenne sur 20" error={errors["bac.average"]}>
              {(p) => (
                <Input
                  {...p}
                  inputMode="decimal"
                  value={form.bac.average}
                  onChange={(e) => setBac({ average: e.target.value }, "bac.average")}
                />
              )}
            </FormField>
          </div>

          <div className="space-y-3">
            <div>
              <h3 className="text-sm font-medium">Notes par matière</h3>
              <p className="text-xs text-muted-foreground">Facultatif : certaines formations demandent une note minimale.</p>
            </div>
            {form.bac.subjects.map((s, i) => {
              const at = `bac.subject_grades.${i}`;
              const name = s.key ? BAC_SUBJECT_LABELS[s.key] : `ligne ${i + 1}`;
              return (
                <div key={i} className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-2 sm:grid-cols-[minmax(0,1fr)_8rem_auto]">
                  <div className="col-span-2 space-y-1.5 sm:col-span-1">
                    <Select
                      {...controlProps(`${at}.key`, errors[`${at}.key`])}
                      aria-label={`Matière, ligne ${i + 1}`}
                      value={s.key}
                      onChange={(e) => setSubject(i, { key: e.target.value as typeof s.key }, "key")}
                    >
                      <option value="">Choisir une matière</option>
                      {options(
                        Object.fromEntries(
                          Object.entries(BAC_SUBJECT_LABELS).filter(
                            ([key]) => key === s.key || !usedSubjects.has(key as typeof s.key),
                          ),
                        ),
                      )}
                    </Select>
                    <FieldError name={`${at}.key`} error={errors[`${at}.key`]} />
                  </div>
                  <div className="space-y-1.5">
                    <Input
                      {...controlProps(`${at}.grade`, errors[`${at}.grade`])}
                      aria-label={`Note sur 20, ${name}`}
                      inputMode="decimal"
                      value={s.grade}
                      onChange={(e) => setSubject(i, { grade: e.target.value }, "grade")}
                    />
                    <FieldError name={`${at}.grade`} error={errors[`${at}.grade`]} />
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Retirer la note, ${name}`}
                    onClick={() => {
                      setBac({ subjects: form.bac.subjects.filter((_, j) => j !== i) }, "bac.subject_grades");
                      focusRef.current = "#profil-ajouter-note";
                    }}
                  >
                    <Trash2 />
                  </Button>
                </div>
              );
            })}
            {subjectsLeft && (
              <Button
                id="profil-ajouter-note"
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  focusRef.current = `#${fieldId(`bac.subject_grades.${form.bac.subjects.length}.key`)}`;
                  setBac({ subjects: [...form.bac.subjects, { key: "", grade: "" }] });
                }}
              >
                <Plus /> Ajouter une note
              </Button>
            )}
          </div>
        </Section>

        {showYears && (
          <Section
            title="Années d'études supérieures"
            description="Une ligne par année suivie après le bac. Le niveau d'entrée possible en dépend."
          >
            <OfficialRecords records={yearRecords} />
            {form.university_years.map((y, i) => {
              const at = `university_years.${i}`;
              return (
                <div key={i} role="group" aria-label={`Année d'études ${i + 1}`} className="space-y-4 rounded-md border p-4">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-sm font-medium">Année d&apos;études {i + 1}</h3>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label={`Retirer l'année d'études ${i + 1}`}
                      onClick={() => {
                        update({ university_years: form.university_years.filter((_, j) => j !== i) }, "university_years");
                        focusRef.current = "#profil-ajouter-annee";
                      }}
                    >
                      <Trash2 /> Retirer
                    </Button>
                  </div>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <FormField name={`${at}.institution_name`} label="Établissement" required error={errors[`${at}.institution_name`]}>
                      {(p) => (
                        <Input
                          {...p}
                          maxLength={LABEL_MAX}
                          value={y.institution_name}
                          onChange={(e) => setYear(i, { institution_name: e.target.value }, "institution_name")}
                        />
                      )}
                    </FormField>
                    <FormField name={`${at}.diploma_label`} label="Formation suivie" error={errors[`${at}.diploma_label`]}>
                      {(p) => (
                        <Input
                          {...p}
                          maxLength={LABEL_MAX}
                          value={y.diploma_label}
                          onChange={(e) => setYear(i, { diploma_label: e.target.value }, "diploma_label")}
                        />
                      )}
                    </FormField>
                    <FormField name={`${at}.year`} label="Année de fin" required error={errors[`${at}.year`]}>
                      {(p) => (
                        <Input
                          {...p}
                          inputMode="numeric"
                          maxLength={4}
                          value={y.year}
                          onChange={(e) => setYear(i, { year: e.target.value }, "year")}
                        />
                      )}
                    </FormField>
                    <FormField name={`${at}.average`} label="Moyenne sur 20" error={errors[`${at}.average`]}>
                      {(p) => (
                        <Input
                          {...p}
                          inputMode="decimal"
                          value={y.average}
                          onChange={(e) => setYear(i, { average: e.target.value }, "average")}
                        />
                      )}
                    </FormField>
                  </div>
                </div>
              );
            })}
            {form.university_years.length < UNIVERSITY_YEARS_MAX && (
              <Button
                id="profil-ajouter-annee"
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  focusRef.current = `#${fieldId(`university_years.${form.university_years.length}.institution_name`)}`;
                  update({
                    university_years: [
                      ...form.university_years,
                      { year: "", institution_name: "", diploma_label: "", average: "" },
                    ],
                  });
                }}
              >
                <Plus /> Ajouter une année
              </Button>
            )}
          </Section>
        )}

        <Section title="Diplôme du supérieur" description="Le diplôme le plus élevé déjà obtenu après le bac.">
          <OfficialRecords records={diplomaRecords} />
          <FormField
            name="higher_diploma.diploma"
            label="Diplôme obtenu"
            hint={
              diplomaRecords.length
                ? "Déclare seulement un diplôme qui n'est pas déjà dans la liste ci-dessus."
                : "« Aucun » est une réponse. « Non renseigné » veut dire que tu n'as pas encore répondu."
            }
            error={errors["higher_diploma.diploma"]}
          >
            {(p) => (
              <Select
                {...p}
                value={diploma}
                onChange={(e) =>
                  setDiploma({ diploma: e.target.value as FormValues["higher_diploma"]["diploma"] }, "higher_diploma")
                }
              >
                <option value="">Non renseigné</option>
                {/* Un relevé officiel prouve un diplôme : « aucun » le contredirait. */}
                {(diplomaRecords.length === 0 || diploma === "none") && <option value="none">Aucun</option>}
                {options(OBTAINED_DIPLOMA_LABELS)}
              </Select>
            )}
          </FormField>
          {obtained && (
            <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_10rem]">
              <FormField name="higher_diploma.label" label="Intitulé du diplôme" required error={errors["higher_diploma.label"]}>
                {(p) => (
                  <Input
                    {...p}
                    maxLength={LABEL_MAX}
                    value={form.higher_diploma.label}
                    onChange={(e) => setDiploma({ label: e.target.value }, "higher_diploma.label")}
                  />
                )}
              </FormField>
              <FormField name="higher_diploma.year" label="Année" required error={errors["higher_diploma.year"]}>
                {(p) => (
                  <Input
                    {...p}
                    inputMode="numeric"
                    maxLength={4}
                    value={form.higher_diploma.year}
                    onChange={(e) => setDiploma({ year: e.target.value }, "higher_diploma.year")}
                  />
                )}
              </FormField>
            </div>
          )}
        </Section>

        <Section title="Intérêts et objectif">
          <div className="space-y-3">
            <FormField
              name="interests"
              label="Domaines qui t'intéressent"
              hint="Ajoute un domaine à la fois : ils servent à chercher les formations."
              error={errors.interests}
            >
              {(p) => (
                <div className="flex gap-2">
                  <Input
                    {...p}
                    maxLength={LABEL_MAX}
                    value={form.interest_draft}
                    onChange={(e) => update({ interest_draft: e.target.value }, "interests")}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && form.interest_draft.trim()) {
                        e.preventDefault();
                        commitInterest();
                      }
                    }}
                  />
                  <Button type="button" variant="outline" disabled={!form.interest_draft.trim()} onClick={commitInterest}>
                    <Plus /> Ajouter
                  </Button>
                </div>
              )}
            </FormField>
            {form.interests.length > 0 && (
              <ul className="flex flex-wrap gap-2" aria-label="Domaines ajoutés">
                {form.interests.map((interest, i) => (
                  <li key={i} className="flex max-w-full items-center gap-1 rounded-full border bg-muted/50 py-0.5 ps-3 pe-1 text-sm">
                    <span className="min-w-0 break-words">{interest}</span>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      className="rounded-full"
                      aria-label={`Retirer ${interest}`}
                      onClick={() => {
                        update({ interests: form.interests.filter((_, j) => j !== i) }, "interests");
                        focusRef.current = `#${fieldId("interests")}`;
                      }}
                    >
                      <X />
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <FormField
            name="goals"
            label="Objectif après la formation"
            hint="Un métier, une poursuite d'études, un projet."
            error={errors.goals}
          >
            {(p) => (
              <Textarea
                {...p}
                maxLength={GOALS_MAX}
                value={form.goals}
                onChange={(e) => update({ goals: e.target.value }, "goals")}
              />
            )}
          </FormField>
        </Section>
      </fieldset>

      <div className="mt-6 space-y-3">
        <div id="profil-message" tabIndex={-1} role={notice?.tone === "error" ? "alert" : "status"} className="text-sm outline-none">
          {notice && (
            <p
              className={
                notice.tone === "error"
                  ? "text-red-700 dark:text-red-400"
                  : notice.tone === "success"
                    ? "text-emerald-700 dark:text-emerald-400"
                    : undefined
              }
            >
              {notice.text}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" aria-disabled={saving} className="aria-disabled:opacity-50">
            {saving && <Loader2 className="animate-spin" />} {saving ? "Enregistrement…" : "Enregistrer mon profil"}
          </Button>
          <p className="text-xs text-muted-foreground">
            {dirty
              ? "Modifications non enregistrées."
              : profile && notice?.tone !== "success" && `Dernier enregistrement : ${formatDateTime(profile.updated_at)}.`}
          </p>
        </div>
      </div>
    </form>
  );
}

"use client";

/** Récapitulatif avant soumission : tout ce qui part au responsable, relu depuis le serveur. */
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, CircleHelp, FileText, Loader2, Pencil, Send, XCircle } from "lucide-react";
import { Loading } from "@/components/app/loading";
import { Notice } from "@/components/app/notice";
import { Button } from "@/components/ui/button";
import { getMyProfile, type CandidateProfile } from "@/lib/api/candidate-profile";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import {
  getDocuments,
  getPreregistration,
  submitPreregistration,
  type CriterionStatus,
  type Eligibility,
  type Preregistration,
  type PreregistrationDocuments,
} from "@/lib/api/preregistrations";
import { BAC_SECTION_LABELS, CANDIDATE_TYPE_LABELS } from "@/lib/api/profile-options";
import { getProgramme } from "@/lib/api/programmes";
import { useAuth } from "@/lib/auth/use-auth";
import { cn } from "@/lib/utils";

const message = (err: unknown) => userMessage(apiErrorFromException(err));

interface Data {
  row: Preregistration;
  profile: CandidateProfile | null;
  documents: PreregistrationDocuments;
  speciality: string | null;
}

async function load(id: string): Promise<Data> {
  const [row, profile, documents] = await Promise.all([getPreregistration(id), getMyProfile(), getDocuments(id)]);
  const programme = row.speciality_id ? await getProgramme(row.programme.id) : null;
  return {
    row,
    profile,
    documents,
    speciality: programme?.specialities.find((s) => s.id === row.speciality_id)?.name ?? null,
  };
}

export function Recap({
  preregistrationId,
  onEdit,
  onSubmitted,
}: {
  preregistrationId: string;
  onEdit: (step: "choice" | "documents") => void;
  onSubmitted: (row: Preregistration) => void;
}) {
  const { user } = useAuth();
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let current = true;
    load(preregistrationId).then(
      (found) => current && setData(found),
      (err) => current && setError(message(err)),
    );
    return () => {
      current = false;
    };
  }, [preregistrationId]);

  if (!data) return error ? <Notice notice={{ tone: "error", text: error }} /> : <Loading />;
  const { row, profile, documents, speciality } = data;
  const missing = row.completeness?.missing ?? [];
  const complete = row.completeness?.complete ?? false;
  const bac = profile?.academic_records.find((r) => r.record_type === "bac");

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      onSubmitted(await submitPreregistration(row.id));
    } catch (err) {
      setError(message(err));
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold">Relis avant d&apos;envoyer</h2>
        <p className="text-sm text-muted-foreground">
          Après l&apos;envoi, tu ne pourras plus modifier ce dossier, sauf si le responsable te demande un complément.
        </p>
      </div>

      <div className="divide-y rounded-xl border">
        <Section title="Formation" action={<EditButton label="la formation" onClick={() => onEdit("choice")} />}>
          <Line label="Formation">
            {row.programme.name} ({row.programme.institution})
          </Line>
          <Line label="Spécialité">{speciality ?? "À décider plus tard"}</Line>
          <Line label="Rentrée">
            {row.academic_year}, année d&apos;entrée : {row.entry_level}
          </Line>
          <Line label="Contact par e-mail">{row.consents.contact_by_email ? "Accepté" : "Non accepté"}</Line>
        </Section>
        <Section
          title="Toi"
          action={
            <Button asChild size="sm" variant="ghost">
              <Link href="/candidat/profil">
                <Pencil /> Modifier <span className="sr-only">mon profil</span>
              </Link>
            </Button>
          }
        >
          <Line label="Nom">{user?.full_name}</Line>
          <Line label="E-mail">{user?.email}</Line>
          <Line label="Date de naissance">
            {profile?.birth_date
              ? new Date(profile.birth_date).toLocaleDateString("fr-FR", { dateStyle: "long", timeZone: "UTC" })
              : "Non renseignée"}
          </Line>
          <Line label="Situation">{profile ? CANDIDATE_TYPE_LABELS[profile.candidate_type] : "Non renseignée"}</Line>
          <Line label="Bac">
            {bac
              ? [
                  BAC_SECTION_LABELS[bac.bac_section as keyof typeof BAC_SECTION_LABELS] ?? bac.bac_section,
                  bac.year,
                  bac.overall_average && `${bac.overall_average.replace(".", ",")}/20`,
                ]
                  .filter(Boolean)
                  .join(" · ")
              : "Non renseigné"}
          </Line>
        </Section>
        <Section title="Pièces" action={<EditButton label="les pièces" onClick={() => onEdit("documents")} />}>
          <ul className="space-y-1.5 sm:col-span-2">
            {documents.required.map((piece) => (
              <li key={piece.doc_type} className="flex items-center gap-2">
                {piece.deposited ? (
                  <CheckCircle2 className="size-4 text-emerald-600" aria-hidden />
                ) : (
                  <FileText className="size-4 text-amber-600" aria-hidden />
                )}
                {piece.label}
                <span className="text-muted-foreground">{piece.deposited ? "déposé" : "à déposer"}</span>
              </li>
            ))}
          </ul>
        </Section>
      </div>

      {row.eligibility && <EligibilityPanel eligibility={row.eligibility} />}

      {missing.length > 0 && (
        <div className="space-y-2 rounded-md border border-amber-500/50 bg-amber-500/10 px-4 py-3 text-sm">
          <p className="flex items-center gap-2 font-medium">
            <AlertTriangle className="size-4 text-amber-600" aria-hidden /> Il manque encore :
          </p>
          <ul className="list-disc space-y-1 ps-5">
            {missing.map((m) => (
              <li key={m.field}>{m.message}</li>
            ))}
          </ul>
        </div>
      )}

      {error && <Notice notice={{ tone: "error", text: error }} />}
      {complete && (
        <label className="flex cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm transition-colors hover:bg-accent/50 has-checked:border-sky-600">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-sky-600"
            checked={checked}
            onChange={(e) => setChecked(e.target.checked)}
          />
          J&apos;ai relu mon dossier et les informations sont exactes.
        </label>
      )}
      <Button className="w-full sm:w-auto" disabled={!complete || !checked || busy} onClick={() => void submit()}>
        {busy ? <Loader2 className="animate-spin" /> : <Send />} Soumettre mon dossier
      </Button>
    </div>
  );
}

function Section({ title, action, children }: { title: string; action: ReactNode; children: ReactNode }) {
  return (
    <section className="space-y-2 p-4">
      <div className="flex items-center justify-between gap-2">
        <h3 className="font-medium">{title}</h3>
        {action}
      </div>
      <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">{children}</dl>
    </section>
  );
}

function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="break-words">{children}</dd>
    </div>
  );
}

function EditButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button size="sm" variant="ghost" onClick={onClick}>
      <Pencil /> Modifier <span className="sr-only">{label}</span>
    </Button>
  );
}

const VERDICTS: Record<Eligibility["status"], string> = {
  met: "Ton profil répond aux conditions publiées",
  not_met: "Une condition publiée n'est pas remplie",
  unknown: "Il manque des informations pour vérifier les conditions",
  no_official_condition: "Aucune condition publiée à vérifier",
};

const CRITERION_ICONS: Record<CriterionStatus, { icon: typeof CheckCircle2; className: string }> = {
  met: { icon: CheckCircle2, className: "text-emerald-600" },
  not_met: { icon: XCircle, className: "text-red-700 dark:text-red-400" },
  unknown: { icon: CircleHelp, className: "text-amber-600" },
};

function EligibilityPanel({ eligibility }: { eligibility: Eligibility }) {
  const { icon: Icon, className } =
    CRITERION_ICONS[eligibility.status === "no_official_condition" ? "unknown" : eligibility.status];
  return (
    <details className="group rounded-xl border p-4 text-sm">
      <summary className="flex cursor-pointer items-center gap-2 font-medium">
        <Icon className={cn("size-4 shrink-0", className)} aria-hidden />
        {VERDICTS[eligibility.status]}
        <span className="ms-auto text-xs font-normal text-muted-foreground group-open:hidden">Voir le détail</span>
      </summary>
      <div className="mt-3 space-y-3">
        {eligibility.verdicts.map((verdict) => (
          <ul key={verdict.condition_id} className="space-y-1.5">
            {verdict.criteria.map((c) => {
              const { icon: CriterionIcon, className: tone } = CRITERION_ICONS[c.status];
              return (
                <li key={c.criterion} className="flex items-start gap-2">
                  <CriterionIcon className={cn("mt-0.5 size-4 shrink-0", tone)} aria-hidden />
                  <span>{c.explanation}</span>
                </li>
              );
            })}
          </ul>
        ))}
        <p className="text-xs text-muted-foreground">{eligibility.disclaimer}</p>
      </div>
    </details>
  );
}

"use client";

/** Fiche d'un dossier dans un panneau latéral : avancement, profil déclaré, rendez-vous. */
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { Loading } from "@/components/app/loading";
import { Modal } from "@/components/app/modal";
import { Notice } from "@/components/app/notice";
import { StageProgress, StatusBadge } from "@/components/app/preregistration-status";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { APPOINTMENT_STATUS_LABELS, APPOINTMENT_TYPE_LABELS, MODE_LABELS } from "@/lib/api/appointments";
import {
  getTrackedCandidate,
  testLabel,
  type TrackedCandidate,
  type TrackedCandidateDetail,
} from "@/lib/api/candidate-tracking";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import { BAC_SECTION_LABELS } from "@/lib/api/profile-options";
import { tunisDate, tunisTime } from "@/lib/dates/tunis";

const CANDIDATE_TYPES = {
  new_bachelor: "Nouveau bachelier",
  transfer: "Déjà en études supérieures",
  other: "Autre situation",
} as const;
const RECORD_TYPES = { bac: "Bac", university_year: "Année universitaire", other_diploma: "Diplôme" } as const;
const SOURCES = {
  declared: "déclaré",
  extracted_from_document: "lu dans un document",
  staff_verified: "vérifié",
} as const;

export function CandidatePanel({ row, onClose }: { row: TrackedCandidate; onClose: () => void }) {
  const [detail, setDetail] = useState<TrackedCandidateDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    getTrackedCandidate(row.preregistration_id).then(
      (found) => current && setDetail(found),
      (err) => current && setError(userMessage(apiErrorFromException(err))),
    );
    return () => {
      current = false;
    };
  }, [row.preregistration_id]);

  return (
    <Modal side title={row.full_name} description={row.email} onClose={onClose}>
      <div className="space-y-6 text-sm">
        <section className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p>
              <span className="block font-medium">{row.programme.name}</span>
              <span className="text-muted-foreground">
                {row.programme.institution} · {row.academic_year} · année d&apos;entrée : {row.entry_level}
              </span>
            </p>
            <StatusBadge status={row.status} />
          </div>
          <StageProgress status={row.status} />
        </section>
        <Section title="Test">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p>{testLabel(row)}</p>
            {(row.test_status === "submitted" || row.test_status === "graded") && (
              <Button asChild size="sm" variant="outline">
                <Link href="/staff/rapports">Voir les rapports</Link>
              </Button>
            )}
          </div>
        </Section>
        {error && <Notice notice={{ tone: "error", text: error }} />}
        {!detail && !error && <Loading />}
        {detail && (
          <>
            <Section title="Rendez-vous">
              {detail.appointments.length === 0 && <p className="text-muted-foreground">Aucun rendez-vous.</p>}
              <ul className="space-y-2">
                {detail.appointments.map((a) => (
                  <li key={a.id} className="flex items-start justify-between gap-2 rounded-lg border p-3">
                    <span>
                      <span className="block font-medium">{APPOINTMENT_TYPE_LABELS[a.type]}</span>
                      <span className="text-muted-foreground">
                        {a.starts_at
                          ? [
                              `${tunisDate(a.starts_at)}, ${tunisTime(a.starts_at)}`,
                              a.location ?? (a.mode && MODE_LABELS[a.mode]),
                            ]
                              .filter(Boolean)
                              .join(" · ")
                          : "Créneaux proposés au candidat"}
                      </span>
                    </span>
                    <Badge variant="outline">{APPOINTMENT_STATUS_LABELS[a.status]}</Badge>
                  </li>
                ))}
              </ul>
            </Section>
            <Section title="Profil">
              <dl className="grid grid-cols-2 gap-3">
                <Line label="Situation">{CANDIDATE_TYPES[detail.profile.candidate_type]}</Line>
                <Line label="Ville">{detail.profile.city ?? "Non renseignée"}</Line>
                {detail.profile.interests.length > 0 && (
                  <Line label="Centres d'intérêt">{detail.profile.interests.join(", ")}</Line>
                )}
                {detail.profile.goals && <Line label="Projet">{detail.profile.goals}</Line>}
              </dl>
              <ul className="space-y-2">
                {detail.profile.academic_records.map((r) => (
                  <li key={r.id} className="flex items-start justify-between gap-2 rounded-lg border p-3">
                    <span>
                      <span className="block font-medium">
                        {RECORD_TYPES[r.record_type]} {r.year}
                      </span>
                      <span className="text-muted-foreground">
                        {[
                          r.bac_section &&
                            (BAC_SECTION_LABELS[r.bac_section as keyof typeof BAC_SECTION_LABELS] ?? r.bac_section),
                          r.diploma_label,
                          r.institution_name,
                          r.overall_average && `${r.overall_average.replace(".", ",")}/20`,
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </span>
                    </span>
                    <Badge variant="outline">{SOURCES[r.source]}</Badge>
                  </li>
                ))}
              </ul>
            </Section>
          </>
        )}
      </div>
    </Modal>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-3 border-t pt-4">
      <h3 className="font-medium">{title}</h3>
      {children}
    </section>
  );
}

function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

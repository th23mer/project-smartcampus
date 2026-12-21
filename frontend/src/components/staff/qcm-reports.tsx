"use client";

/**
 * Rapports de test (SA-80) : liste des tests terminés, puis rapport et bouton « Valider ».
 * La note vient du code ; les phrases écrites par l'IA sont signalées comme telles.
 */
import { useCallback, useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import {
  getReport,
  isReady,
  LEVEL_LABELS,
  listReports,
  optionText,
  retryReport,
  STATE_LABELS,
  validateReport,
  type Finding,
  type QcmReport,
  type QcmReportSummary,
  type ReportItem,
} from "@/lib/api/qcm-reports";

const date = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }) : "—";

const message = (err: unknown) => userMessage(apiErrorFromException(err));

export function QcmReports() {
  const [rows, setRows] = useState<QcmReportSummary[] | null>(null);
  const [report, setReport] = useState<QcmReport | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(
    () =>
      listReports()
        .then((page) => setRows(page.items))
        .catch((err) => setError(message(err))),
    [],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function run(action: () => Promise<void>) {
    setPending(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(message(err));
    } finally {
      setPending(false);
    }
  }

  const open = (id: string) => run(async () => setReport(await getReport(id)));
  const validate = (id: string) =>
    run(async () => {
      setReport(await validateReport(id));
      await refresh();
    });
  const retry = (id: string) =>
    run(async () => {
      await retryReport(id);
      await refresh();
    });

  return (
    <div className="space-y-6">
      {error && (
        <p className="text-sm text-red-700 dark:text-red-400" role="alert">
          {error}
        </p>
      )}
      {report ? (
        <ReportView
          report={report}
          pending={pending}
          onBack={() => setReport(null)}
          onValidate={() => void validate(report.qcm_id)}
        />
      ) : (
        <ReportList
          rows={rows}
          failed={error !== null}
          pending={pending}
          onOpen={(id) => void open(id)}
          onRetry={(id) => void retry(id)}
        />
      )}
    </div>
  );
}

function ReportList({
  rows,
  failed,
  pending,
  onOpen,
  onRetry,
}: {
  rows: QcmReportSummary[] | null;
  failed: boolean;
  pending: boolean;
  onOpen: (id: string) => void;
  onRetry: (id: string) => void;
}) {
  if (rows === null) return failed ? null : <p className="text-sm text-muted-foreground">Chargement…</p>;
  if (rows.length === 0) return <p className="text-sm text-muted-foreground">Aucun test terminé pour le moment.</p>;
  return (
    <ul className="space-y-3">
      {rows.map((row) => (
        <li key={row.qcm_id} className="flex flex-wrap items-center gap-4 rounded-xl border bg-card p-4 text-sm">
          <div className="min-w-0 flex-1">
            <p className="font-medium">{row.candidate_name}</p>
            <p className="text-muted-foreground">
              {row.programme_name} · test remis le {date(row.submitted_at)}
            </p>
            {row.state_reason && <p className="mt-1 text-xs text-muted-foreground">{row.state_reason}</p>}
          </div>
          {row.score !== null && <span className="font-semibold tabular-nums">{row.score} / 100</span>}
          <Badge variant={row.state === "to_validate" ? "default" : row.state === "failed" ? "destructive" : "secondary"}>
            {STATE_LABELS[row.state]}
          </Badge>
          {isReady(row) && (
            <Button size="sm" variant="outline" disabled={pending} onClick={() => onOpen(row.qcm_id)}>
              Ouvrir
            </Button>
          )}
          {row.state === "failed" && (
            <Button size="sm" variant="outline" disabled={pending} onClick={() => onRetry(row.qcm_id)}>
              Relancer
            </Button>
          )}
        </li>
      ))}
    </ul>
  );
}

function ReportView({
  report,
  pending,
  onBack,
  onValidate,
}: {
  report: QcmReport;
  pending: boolean;
  onBack: () => void;
  onValidate: () => void;
}) {
  const unreliable = report.items.filter((i) => !i.reliable);
  return (
    <div className="space-y-6">
      <Button variant="ghost" size="sm" onClick={onBack}>
        ← Tous les rapports
      </Button>

      <Card>
        <CardHeader>
          <CardTitle>{report.candidate_name}</CardTitle>
          <CardDescription>
            {report.programme_name} · test remis le {date(report.submitted_at)}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 text-sm">
          <p className="flex flex-wrap items-center gap-3">
            <span className="text-3xl font-semibold tabular-nums">
              {report.score} / {report.max_score}
            </span>
            {report.level && <Badge variant="secondary">{LEVEL_LABELS[report.level]}</Badge>}
          </p>
          <p>{report.overview ?? "Synthèse non disponible : le texte proposé par l'IA n'a pas passé les contrôles."}</p>
          {unreliable.length > 0 && (
            <p className="rounded-md border border-amber-500/50 bg-amber-500/10 p-3">
              Réponses impossibles à évaluer de façon fiable, non comptées dans la note :{" "}
              {unreliable.map((i) => `question ${i.position}`).join(", ")}. À lire plus bas.
            </p>
          )}
          <table className="w-full text-start">
            <thead className="text-xs text-muted-foreground">
              <tr>
                <th className="py-1 text-start font-medium">Critère</th>
                <th className="py-1 text-end font-medium">Résultat</th>
                <th className="py-1 text-end font-medium">Poids</th>
              </tr>
            </thead>
            <tbody>
              {report.criteria.map((c) => (
                <tr key={c.key} className="border-t">
                  <td className="py-2">{c.label}</td>
                  <td className="py-2 text-end tabular-nums">
                    {c.measured ? `${c.earned} / ${c.possible} (${c.percent} %)` : "non mesuré, poids réparti"}
                  </td>
                  <td className="py-2 text-end tabular-nums">{c.weight_percent} %</td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      <div className="grid gap-6 md:grid-cols-2">
        <Findings title="Points forts" rows={report.strengths} empty="Aucun point fort marqué dans ce test." />
        <Findings title="Difficultés" rows={report.difficulties} empty="Aucune difficulté marquée dans ce test." />
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">À aborder pendant l&apos;entretien</CardTitle>
          <CardDescription>Questions suggérées par l&apos;IA à partir du test ; vous restez libre des vôtres.</CardDescription>
        </CardHeader>
        <CardContent>
          <ol className="list-decimal space-y-3 ps-5 text-sm">
            {report.interview_points.map((p) => (
              <li key={p.topic + p.reason}>
                <p className="font-medium">{p.topic}</p>
                <p className="text-xs text-muted-foreground">{p.reason}</p>
                {p.question && <p className="mt-1">« {p.question} »</p>}
              </li>
            ))}
          </ol>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Réponses du candidat</CardTitle>
        </CardHeader>
        <CardContent>
          <ol className="space-y-4 text-sm">
            {report.items.map((item) => (
              <Answer key={item.position} item={item} />
            ))}
          </ol>
        </CardContent>
      </Card>

      <div className="flex flex-wrap items-center gap-4">
        {report.state === "validated" ? (
          <p className="text-sm">Rapport validé le {date(report.validated_at)}. Le candidat peut réserver son entretien.</p>
        ) : (
          <>
            <Button disabled={pending} onClick={onValidate}>
              Valider le rapport
            </Button>
            <p className="text-sm text-muted-foreground">
              Le candidat sera prévenu et pourra réserver. Ce n&apos;est pas une décision d&apos;admission.
            </p>
          </>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        Note calculée par le code. Textes et analyse des réponses ouvertes : {report.generated_by_model}.
      </p>
    </div>
  );
}

function Findings({ title, rows, empty }: { title: string; rows: Finding[]; empty: string }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {rows.length === 0 && <p className="text-muted-foreground">{empty}</p>}
        {rows.map((f) => (
          <div key={f.topic + f.reason}>
            <p className="font-medium">{f.topic}</p>
            {f.text && <p>{f.text}</p>}
            <p className="text-xs text-muted-foreground">{f.reason}</p>
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

function Answer({ item }: { item: ReportItem }) {
  return (
    <li className="border-t pt-3 first:border-t-0 first:pt-0">
      <p className="font-medium">
        {item.position}. {item.stem}
      </p>
      {item.question_type === "choice" ? (
        <p className="mt-1">
          {item.is_correct ? "✓" : "✗"} {optionText(item, item.answer_keys)}
          {!item.is_correct && (
            <span className="text-muted-foreground"> · attendu : {optionText(item, item.correct_keys)}</span>
          )}
        </p>
      ) : (
        <div className="mt-1 space-y-1">
          <p className="whitespace-pre-line rounded-md bg-muted p-3">{item.answer_text}</p>
          {!item.reliable && <p className="font-medium text-amber-700 dark:text-amber-400">Non comptée. {item.issue}</p>}
          <ul>
            {item.elements.map((e) => (
              <li key={e.label}>
                {e.present ? "✓" : "✗"} {e.label}
                {e.quote && <span className="text-muted-foreground"> : « {e.quote} »</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </li>
  );
}

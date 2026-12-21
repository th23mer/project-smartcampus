"use client";

/** Import d'un fichier Excel ou CSV : aperçu ligne par ligne, puis enregistrement en brouillons. */
import { useRef, useState } from "react";
import { Download, Upload } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import { downloadFeeTemplate, importFees, type FeeImportReport, type FeeImportRow } from "@/lib/api/fees";
import { CATEGORY_LABELS, formatMoney } from "@/lib/fees/form";

const ACTIONS: Record<FeeImportRow["action"], string> = {
  create: "À créer",
  update: "À modifier",
  unchanged: "Inchangée",
  error: "Erreur",
};

const plural = (n: number, one: string, many: string) => `${n} ${n > 1 ? many : one}`;

const describe = (row: FeeImportRow) =>
  [
    row.programme_code,
    row.speciality_code,
    row.academic_year,
    row.study_year && `année ${row.study_year}`,
    row.student_category && CATEGORY_LABELS[row.student_category as keyof typeof CATEGORY_LABELS],
  ]
    .filter(Boolean)
    .join(" · ");

export function FeeImport({ onImported }: { onImported: (text: string) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [report, setReport] = useState<FeeImportReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (raw) {
      const err = apiErrorFromException(raw);
      setError([userMessage(err), ...err.validationIssues.map((i) => `${i.field} : ${i.issue}`)].join(" "));
      // L'aperçu affiché ne correspond plus à la base : il faut le refaire.
      if (err.status === 409) setReport(null);
    } finally {
      setBusy(false);
    }
  }

  const download = (withCurrent: boolean) =>
    run(async () => {
      const url = URL.createObjectURL(await downloadFeeTemplate(withCurrent));
      const link = document.createElement("a");
      link.href = url;
      link.download = withCurrent ? "frais-actuels.xlsx" : "frais-modele.xlsx";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    });

  const preview = (chosen: File) => run(async () => setReport(await importFees(chosen)));

  const apply = (chosen: File, fingerprint: string) =>
    run(async () => {
      const done = await importFees(chosen, fingerprint);
      setFile(null);
      setReport(null);
      if (inputRef.current) inputRef.current.value = "";
      onImported(
        `Import enregistré : ${plural(done.created, "brouillon créé", "brouillons créés")}, ${plural(done.updated, "modifié", "modifiés")}. Rien n'est visible des candidats avant publication.`,
      );
    });

  const writes = report ? report.created + report.updated : 0;

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Importer un fichier</h2>
        </CardTitle>
        <CardDescription>
          Excel (.xlsx) ou CSV. Un aperçu s&apos;affiche avant tout enregistrement ; les grilles publiées ne sont jamais
          modifiées par l&apos;import.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void download(false)}>
            <Download /> Modèle vide
          </Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void download(true)}>
            <Download /> Modèle avec les frais actuels
          </Button>
        </div>
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-60 flex-1 space-y-1.5">
            <label htmlFor="frais-fichier" className="block text-sm font-medium">
              Fichier rempli
            </label>
            <Input
              id="frais-fichier"
              ref={inputRef}
              type="file"
              accept=".xlsx,.csv"
              disabled={busy}
              onChange={(e) => {
                setFile(e.target.files?.[0] ?? null);
                setReport(null);
                setError(null);
              }}
            />
          </div>
          <Button disabled={busy || !file} onClick={() => file && void preview(file)}>
            <Upload /> {busy ? "Patienter…" : "Vérifier le fichier"}
          </Button>
        </div>

        {error && (
          <p role="alert" className="text-sm text-red-700 dark:text-red-400">
            {error}
          </p>
        )}

        {report && file && (
          <div className="space-y-3">
            <p className="text-sm" role="status">
              {report.created} à créer · {report.updated} à modifier · {plural(report.unchanged, "inchangée", "inchangées")}{" "}
              · {report.invalid} en erreur. Rien n&apos;est encore enregistré.
            </p>
            <div className="overflow-x-auto rounded-md border">
              <table className="w-full text-left text-sm">
                <thead className="border-b bg-muted/40 text-xs">
                  <tr>
                    {["Ligne", "Grille", "Scolarité par an", "Total par an", "Résultat"].map((h) => (
                      <th key={h} scope="col" className="px-3 py-2 font-medium">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {report.rows.map((row) => (
                    <tr key={row.line} className="align-top">
                      <td className="px-3 py-2">{row.line}</td>
                      <td className="px-3 py-2">{describe(row) || "—"}</td>
                      <td className="px-3 py-2 whitespace-nowrap">{row.tuition_fee ? formatMoney(row.tuition_fee) : "—"}</td>
                      <td className="px-3 py-2 whitespace-nowrap">{row.annual_total ? formatMoney(row.annual_total) : "—"}</td>
                      <td className="min-w-60 px-3 py-2">
                        <Badge variant={row.action === "error" ? "destructive" : "outline"}>{ACTIONS[row.action]}</Badge>
                        {row.errors.map((e, i) => (
                          <p key={i} className="mt-1 text-xs text-red-700 dark:text-red-400">
                            {e.column && `${e.column} : `}
                            {e.message}
                          </p>
                        ))}
                        {row.warnings.map((w) => (
                          <p key={w} className="mt-1 text-xs text-muted-foreground">
                            {w}
                          </p>
                        ))}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {report.invalid > 0 ? (
              <p className="text-sm text-red-700 dark:text-red-400">
                Corriger les lignes en erreur dans le fichier, puis le choisir à nouveau : tout est enregistré, ou rien.
              </p>
            ) : (
              <Button disabled={busy || writes === 0} onClick={() => void apply(file, report.fingerprint)}>
                {writes === 0 ? "Rien à enregistrer" : `Enregistrer ${plural(writes, "brouillon", "brouillons")}`}
              </Button>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

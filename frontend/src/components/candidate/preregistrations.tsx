"use client";

/**
 * Mes pré-inscriptions : état du dossier, éléments manquants et soumission (SA-74).
 * Le dossier se crée dans le chat ; une fois vérifié, le test et l'entretien s'y passent aussi.
 */
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { PreregistrationDocuments } from "@/components/candidate/preregistration-documents";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import {
  canSubmit,
  listMyPreregistrations,
  STATUS_LABELS,
  submitPreregistration,
  type Preregistration,
} from "@/lib/api/preregistrations";
import { useAuth } from "@/lib/auth/use-auth";

const message = (err: unknown) => userMessage(apiErrorFromException(err));

/** La clé par compte remet tout à zéro si un autre candidat se connecte. */
export function Preregistrations() {
  const { user } = useAuth();
  return user ? <PreregistrationList key={user.id} /> : null;
}

function PreregistrationList() {
  const [rows, setRows] = useState<Preregistration[] | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(
    () =>
      listMyPreregistrations()
        .then(setRows)
        .catch((err) => setError(message(err))),
    [],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function submit(id: string) {
    setPending(id);
    setError(null);
    try {
      await submitPreregistration(id);
      await refresh();
    } catch (err) {
      setError(message(err));
    } finally {
      setPending(null);
    }
  }

  return (
    <div className="space-y-4">
      {error && (
        <p className="text-sm text-red-700 dark:text-red-400" role="alert">
          {error}
        </p>
      )}
      {rows === null && !error && <p className="text-sm text-muted-foreground">Chargement…</p>}
      {rows?.length === 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Aucune pré-inscription</CardTitle>
            <CardDescription>Commence-la avec l&apos;assistant : il te pose les questions une par une.</CardDescription>
          </CardHeader>
          <CardContent>
            <Button asChild>
              <Link href="/candidat/chat">Ouvrir l&apos;assistant</Link>
            </Button>
          </CardContent>
        </Card>
      )}
      {rows?.map((row) => (
        <PreregistrationCard
          key={row.id}
          row={row}
          busy={pending !== null}
          submitting={pending === row.id}
          onSubmit={() => void submit(row.id)}
          onDocumentsChange={refresh}
        />
      ))}
    </div>
  );
}

function PreregistrationCard({
  row,
  busy,
  submitting,
  onSubmit,
  onDocumentsChange,
}: {
  row: Preregistration;
  busy: boolean;
  submitting: boolean;
  onSubmit: () => void;
  onDocumentsChange: () => Promise<void>;
}) {
  const missing = row.completeness?.missing ?? [];
  const profileIncomplete = missing.some((m) => m.field.startsWith("profile"));
  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>{row.programme.name}</CardTitle>
          <Badge variant="outline">{STATUS_LABELS[row.status]}</Badge>
        </div>
        <CardDescription>
          {row.programme.institution} · {row.academic_year} · année d&apos;entrée : {row.entry_level}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <PreregistrationDocuments
          preregistrationId={row.id}
          editable={canSubmit(row)}
          onChange={onDocumentsChange}
        />
        {canSubmit(row) && missing.length > 0 && (
          <>
            <p className="font-medium">Il manque :</p>
            <ul className="list-disc space-y-1 ps-5">
              {missing.map((m) => (
                <li key={m.field}>{m.message}</li>
              ))}
            </ul>
            {profileIncomplete && (
              <Button asChild variant="outline">
                <Link href="/candidat/profil">Compléter mon profil</Link>
              </Button>
            )}
          </>
        )}
        {canSubmit(row) && missing.length === 0 && (
          <>
            <p>Ton dossier est complet. Soumets-le pour ouvrir ton test.</p>
            <Button onClick={onSubmit} disabled={busy}>
              {submitting && <Loader2 className="animate-spin" />} Soumettre mon dossier
            </Button>
          </>
        )}
        {row.status === "under_review" && (
          <>
            <p>Ton dossier est vérifié. Le test, puis la réservation de l&apos;entretien, se font avec l&apos;assistant.</p>
            <Button asChild>
              <Link href="/candidat/chat">Continuer avec l&apos;assistant</Link>
            </Button>
          </>
        )}
      </CardContent>
    </Card>
  );
}

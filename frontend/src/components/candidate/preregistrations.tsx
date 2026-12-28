"use client";

/**
 * Mes pré-inscriptions : état de chaque dossier et formulaire pour en créer un ou le reprendre
 * (SA-74, SA-89). Le dossier peut aussi se créer dans le chat ; le test se passe dans le chat.
 */
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { CalendarClock, FilePlus2, MessageCircle, Pencil, Send } from "lucide-react";
import { Loading } from "@/components/app/loading";
import { Notice, type NoticeContent } from "@/components/app/notice";
import { StageProgress, StatusBadge } from "@/components/app/preregistration-status";
import { PreregistrationDocuments } from "@/components/candidate/preregistration-documents";
import { PreregistrationWizard } from "@/components/candidate/preregistration/wizard";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { getMyProfile } from "@/lib/api/candidate-profile";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import {
  canSubmit,
  getPreregistration,
  listMyPreregistrations,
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
  const [hasProfile, setHasProfile] = useState(false);
  const [wizard, setWizard] = useState<{ row: Preregistration | null } | null>(null);
  const [notice, setNotice] = useState<NoticeContent | null>(null);

  const refresh = useCallback(
    () =>
      Promise.all([listMyPreregistrations(), getMyProfile()])
        .then(([found, profile]) => {
          setRows(found);
          setHasProfile(profile !== null);
        })
        .catch((err) => setNotice({ tone: "error", text: message(err) })),
    [],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);

  function close(result: NoticeContent | null) {
    setWizard(null);
    setNotice(result);
    void refresh();
  }

  async function openExisting(id: string) {
    try {
      const row = await getPreregistration(id);
      if (canSubmit(row)) setWizard({ row });
      else close(null);
    } catch (err) {
      close({ tone: "error", text: message(err) });
    }
  }

  if (wizard) {
    return (
      <PreregistrationWizard
        key={wizard.row?.id ?? "new"}
        initial={wizard.row}
        onOpenExisting={(id) => void openExisting(id)}
        onSubmitted={(row) =>
          close(
            row.status === "incomplete"
              ? { tone: "error", text: "Ton dossier est envoyé, mais il reste incomplet : regarde ce qu'il manque." }
              : { tone: "success", text: "Ton dossier est soumis. Prochaine étape : le test, avec l'assistant." },
          )
        }
        onClose={() => close(null)}
      />
    );
  }

  return (
    <div className="space-y-4">
      <Notice notice={notice} />
      {rows === null && !notice && <Loading />}
      {rows && !hasProfile && (
        <Card>
          <CardHeader>
            <CardTitle>Commence par ton profil</CardTitle>
            <CardDescription>
              Ton bac et ton parcours servent à préparer ta pré-inscription. Il faut les renseigner d&apos;abord.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Button asChild>
              <Link href="/candidat/profil">Compléter mon profil</Link>
            </Button>
          </CardContent>
        </Card>
      )}
      {rows && hasProfile && (
        <button
          type="button"
          onClick={() => {
            setNotice(null);
            setWizard({ row: null });
          }}
          className="flex w-full items-center gap-4 rounded-xl border border-dashed p-5 text-start transition-colors outline-none hover:border-sky-600 hover:bg-sky-600/5 focus-visible:ring-[3px] focus-visible:ring-ring/50"
        >
          <span className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-sky-600/10 text-sky-700 dark:text-sky-300">
            <FilePlus2 className="size-5" aria-hidden />
          </span>
          <span>
            <span className="block font-medium">Nouvelle pré-inscription</span>
            <span className="block text-sm text-muted-foreground">
              Quatre étapes, avec un récapitulatif avant l&apos;envoi.
            </span>
          </span>
        </button>
      )}
      {rows?.map((row) => (
        <PreregistrationCard key={row.id} row={row} onOpen={() => setWizard({ row })} onDocumentsChange={refresh} />
      ))}
    </div>
  );
}

function PreregistrationCard({
  row,
  onOpen,
  onDocumentsChange,
}: {
  row: Preregistration;
  onOpen: () => void;
  onDocumentsChange: () => Promise<void>;
}) {
  const missing = row.completeness?.missing ?? [];
  const editable = canSubmit(row);
  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>{row.programme.name}</CardTitle>
          <StatusBadge status={row.status} />
        </div>
        <CardDescription>
          {row.programme.institution} · {row.academic_year} · année d&apos;entrée : {row.entry_level}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <StageProgress status={row.status} />
        {editable ? (
          <>
            {missing.length > 0 && (
              <div className="space-y-1">
                <p className="font-medium">Il manque :</p>
                <ul className="list-disc space-y-1 ps-5">
                  {missing.map((m) => (
                    <li key={m.field}>{m.message}</li>
                  ))}
                </ul>
              </div>
            )}
            <div className="flex flex-wrap gap-2">
              <Button onClick={onOpen}>
                {missing.length > 0 ? <Pencil /> : <Send />}
                {missing.length > 0 ? "Continuer mon dossier" : "Relire et soumettre"}
              </Button>
              {missing.some((m) => m.field.startsWith("profile")) && (
                <Button asChild variant="outline">
                  <Link href="/candidat/profil">Compléter mon profil</Link>
                </Button>
              )}
            </div>
          </>
        ) : (
          <PreregistrationDocuments preregistrationId={row.id} editable={false} onChange={onDocumentsChange} />
        )}
        {row.status === "under_review" && (
          <>
            <p>Ton dossier est vérifié. Passe le test avec l&apos;assistant, puis réserve ton entretien.</p>
            <div className="flex flex-wrap gap-2">
              <Button asChild>
                <Link href="/candidat/chat">
                  <MessageCircle /> Continuer avec l&apos;assistant
                </Link>
              </Button>
              <Button asChild variant="outline">
                <Link href="/candidat/rendez-vous">
                  <CalendarClock /> Mes rendez-vous
                </Link>
              </Button>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

"use client";

/** Pièces d'une pré-inscription : relevés de notes et diplôme (PDF), dépôt et retrait. */
import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, FileText, Loader2, Trash2, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import {
  deleteDocument,
  getDocuments,
  MAX_DOCUMENT_BYTES,
  uploadDocument,
  type DocumentType,
  type PreregistrationDocuments as Documents,
} from "@/lib/api/preregistrations";

const message = (err: unknown) => userMessage(apiErrorFromException(err));

export function PreregistrationDocuments({
  preregistrationId,
  editable,
  onChange,
}: {
  preregistrationId: string;
  editable: boolean;
  /** Une pièce a changé : le contrôle du dossier est à relire. */
  onChange: () => Promise<void>;
}) {
  const [docs, setDocs] = useState<Documents | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(
    () =>
      getDocuments(preregistrationId)
        .then(setDocs)
        .catch((err) => setError(message(err))),
    [preregistrationId],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      await Promise.all([refresh(), onChange()]);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  function add(type: DocumentType, file: File) {
    if (file.size > MAX_DOCUMENT_BYTES) {
      setError("Le fichier dépasse 10 Mo.");
      return;
    }
    void run(() => uploadDocument(preregistrationId, type, file));
  }

  return (
    <div className="space-y-2">
      <p className="font-medium">Pièces demandées (PDF, 10 Mo max)</p>
      {error && (
        <p className="text-red-700 dark:text-red-400" role="alert">
          {error}
        </p>
      )}
      {docs === null && !error && <p className="text-muted-foreground">Chargement…</p>}
      <ul className="space-y-2">
        {docs?.required.map((piece) => (
          <li key={piece.doc_type} className="space-y-2 rounded-md border p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="flex items-center gap-2">
                {piece.deposited ? (
                  <CheckCircle2 className="size-4 text-green-600" aria-label="Déposé" />
                ) : (
                  <FileText className="size-4 text-muted-foreground" aria-label="À déposer" />
                )}
                {piece.label}
              </span>
              {editable && (
                <Button asChild size="sm" variant="outline">
                  <label
                    aria-disabled={busy}
                    className="cursor-pointer focus-within:ring-2 focus-within:ring-ring aria-disabled:pointer-events-none aria-disabled:opacity-50"
                  >
                    {busy ? <Loader2 className="animate-spin" /> : <Upload />}
                    {piece.deposited ? "Ajouter un autre PDF" : "Déposer"}
                    <input
                      type="file"
                      accept="application/pdf"
                      className="sr-only"
                      disabled={busy}
                      aria-label={`Déposer : ${piece.label}`}
                      onChange={(event) => {
                        const file = event.target.files?.[0];
                        event.target.value = ""; // le même fichier peut être choisi de nouveau
                        if (file) add(piece.doc_type, file);
                      }}
                    />
                  </label>
                </Button>
              )}
            </div>
            {docs.items
              .filter((item) => item.doc_type === piece.doc_type)
              .map((item) => (
                <div key={item.id} className="flex items-center justify-between gap-2 text-muted-foreground">
                  <span className="min-w-0 truncate">
                    {item.file_name}
                    {item.review_status === "rejected" && ` (refusé : ${item.rejection_reason})`}
                  </span>
                  {item.removable && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      aria-label={`Retirer ${item.file_name}`}
                      onClick={() => void run(() => deleteDocument(preregistrationId, item.id))}
                    >
                      <Trash2 />
                    </Button>
                  )}
                </div>
              ))}
          </li>
        ))}
      </ul>
    </div>
  );
}

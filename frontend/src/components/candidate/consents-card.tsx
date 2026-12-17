"use client";

/**
 * Carte « Consentements » de l'espace candidat : cases jamais pré-cochées, enregistrées à
 * chaque changement (journal côté serveur), retrait immédiat. Dont `model_improvement` (RLHF).
 */
import { useEffect, useState } from "react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import { CONSENT_TEXTS, editableConsents, listMyConsents, setMyConsent, type Consent } from "@/lib/api/consents";

export function ConsentsCard() {
  const [consents, setConsents] = useState<Consent[] | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listMyConsents()
      .then((all) => setConsents(editableConsents(all)))
      .catch((err) => setError(userMessage(apiErrorFromException(err))));
  }, []);

  async function toggle(c: Consent, granted: boolean) {
    setPending(c.consent_type);
    setError(null);
    try {
      const saved = await setMyConsent(c.consent_type, granted);
      setConsents((prev) => prev?.map((x) => (x.consent_type === saved.consent_type ? { ...x, ...saved } : x)) ?? null);
    } catch (err) {
      setError(userMessage(apiErrorFromException(err)));
    } finally {
      setPending(null);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Mes consentements</CardTitle>
        <CardDescription>Rien n&apos;est coché par défaut ; chaque changement s&apos;applique tout de suite.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {consents === null && !error && <p className="text-muted-foreground">Chargement…</p>}
        {consents?.map((c) => {
          const text = CONSENT_TEXTS[c.consent_type];
          return (
            <label key={c.consent_type} className="flex items-start gap-2">
              <input
                type="checkbox"
                className="mt-0.5 size-4"
                checked={c.granted}
                disabled={pending === c.consent_type}
                onChange={(e) => void toggle(c, e.target.checked)}
              />
              <span>
                <span className="font-medium">{text?.label}</span>
                <span className="block text-xs text-muted-foreground">{text?.help}</span>
              </span>
            </label>
          );
        })}
        {error && (
          <p className="text-xs text-red-700 dark:text-red-400" role="alert">
            {error}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

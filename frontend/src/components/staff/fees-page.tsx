"use client";

/**
 * Frais de scolarité : liste, saisie, import et publication par l'administration.
 *
 * Une grille publiée ne se modifie pas : « Modifier » ouvre un brouillon à côté, et la grille en
 * vigueur le reste jusqu'à la publication de ce brouillon. Les droits sont vérifiés par le serveur ;
 * l'affichage ne fait que masquer les actions impossibles.
 */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Loader2, Plus } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import {
  archiveFee,
  deleteFee,
  deletePaymentPlan,
  listFees,
  listProgrammes,
  listSpecialities,
  newFeeVersion,
  publishFee,
  type FeeFilters,
  type FeeSchedule,
  type ProgrammeOption,
  type SpecialityOption,
} from "@/lib/api/fees";
import type { Paginated } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/use-auth";
import {
  CATEGORY_LABELS,
  STATUS_LABELS,
  canEditFees,
  canReadFees,
  formatMoney,
  publishProblems,
  sameFeeKey,
} from "@/lib/fees/form";
import { FeeForm } from "./fee-form";
import { FeeImport } from "./fee-import";

export function FeesPage() {
  const { user } = useAuth();
  if (!user) return null;
  if (!canReadFees(user.roles)) {
    return (
      <Card>
        <CardContent className="text-sm">
          Les frais sont gérés par les responsables de formation et la direction.
        </CardContent>
      </Card>
    );
  }
  // La clé remet la page à zéro si le compte change.
  return <Fees key={user.id} canEdit={canEditFees(user.roles)} />;
}

type Notice = { tone: "success" | "error"; lines: string[] };
type Refs = { programmes: ProgrammeOption[]; specialities: SpecialityOption[] };

const formatDate = (iso: string) => iso.split("-").reverse().join("/");

function Fees({ canEdit }: { canEdit: boolean }) {
  const [refs, setRefs] = useState<Refs | null>(null);
  const [filters, setFilters] = useState<FeeFilters>({});
  const [yearText, setYearText] = useState("");
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Paginated<FeeSchedule> | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  /** `null` : fermé ; `"new"` : création ; sinon le brouillon ouvert. */
  const [editing, setEditing] = useState<FeeSchedule | "new" | null>(null);
  const [busy, setBusy] = useState(false);
  /** Augmenter un compteur relance la lecture correspondante. */
  const [listVersion, setListVersion] = useState(0);
  const [refsVersion, setRefsVersion] = useState(0);
  const topRef = useRef<HTMLDivElement>(null);
  const reload = () => setListVersion((v) => v + 1);

  useEffect(() => {
    let current = true; // une réponse dépassée est ignorée
    listFees(filters, page).then(
      (found) => {
        if (!current) return;
        if (page > 1 && found.items.length === 0) setPage(1);
        setData(found);
        setLoadError(null);
      },
      (err) => current && setLoadError(userMessage(apiErrorFromException(err))),
    );
    return () => {
      current = false;
    };
  }, [filters, page, listVersion]);

  useEffect(() => {
    let current = true;
    Promise.all([listProgrammes(), listSpecialities()]).then(
      ([programmes, specialities]) => current && setRefs({ programmes, specialities }),
      (err) => current && setLoadError(userMessage(apiErrorFromException(err))),
    );
    return () => {
      current = false;
    };
  }, [refsVersion]);

  function filter(patch: FeeFilters) {
    setFilters((f) => ({ ...f, ...patch }));
    setPage(1);
  }

  function show(next: FeeSchedule | "new") {
    setEditing(next);
    topRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  /** Lance une action, affiche son résultat et relit la liste, même après un échec. */
  async function act(action: () => Promise<string | null>) {
    if (busy) return;
    setBusy(true);
    setNotice(null);
    try {
      const text = await action();
      if (text) setNotice({ tone: "success", lines: [text] });
    } catch (raw) {
      const err = apiErrorFromException(raw);
      setNotice({ tone: "error", lines: [userMessage(err), ...publishProblems(err.details)] });
    } finally {
      setBusy(false);
      reload();
    }
  }

  const label = (fee: FeeSchedule) => {
    const programme = refs?.programmes.find((p) => p.id === fee.programme_id);
    return `${programme?.name_fr ?? "cette formation"}, ${fee.academic_year}`;
  };

  const publish = (fee: FeeSchedule) => {
    const from = fee.valid_from ? ` à partir du ${formatDate(fee.valid_from)}` : "";
    if (!window.confirm(`Publier les frais de ${label(fee)} (total ${formatMoney(fee.annual_total)}) ? Les candidats et l'assistant les verront${from}.`)) return;
    void act(async () => {
      try {
        await publishFee(fee, false);
      } catch (raw) {
        if (apiErrorFromException(raw).code !== "VALIDITY_OVERLAP") throw raw;
        if (!window.confirm(`Une grille est déjà publiée pour cette période. La remplacer${from} ?`)) return null;
        await publishFee(fee, true);
      }
      setEditing(null);
      return `Frais publiés : ${label(fee)}.`;
    });
  };

  const edit = (fee: FeeSchedule) => {
    if (fee.publication_status === "draft") return show(fee);
    void act(async () => {
      // Un brouillon de la même grille existe peut-être déjà : on le reprend, sans en créer un second.
      const drafts = await listFees({
        programme_id: fee.programme_id,
        academic_year: fee.academic_year,
        publication_status: "draft",
      });
      const existing = drafts.items.find((d) => sameFeeKey(d, fee));
      show(existing ?? (await newFeeVersion(fee)));
      return existing
        ? "Un brouillon existait déjà pour cette grille : il est ouvert ci-dessous. Vérifier ses montants."
        : "Brouillon créé à partir de la grille publiée, qui reste en vigueur jusqu'à la publication du brouillon.";
    });
  };

  const remove = (fee: FeeSchedule) => {
    if (!window.confirm(`Supprimer le brouillon de ${label(fee)} ?`)) return;
    void act(async () => {
      await deleteFee(fee);
      setEditing(null);
      return "Brouillon supprimé.";
    });
  };

  const archive = (fee: FeeSchedule) => {
    if (!window.confirm(`Archiver les frais de ${label(fee)} ? L'assistant ne donnera plus ce prix.`)) return;
    void act(async () => {
      await archiveFee(fee);
      return "Grille archivée.";
    });
  };

  const removePlan = (fee: FeeSchedule, planId: string, planLabel: string) => {
    if (!window.confirm(`Retirer le plan de paiement « ${planLabel} » de ce brouillon ?`)) return;
    void act(async () => {
      await deletePaymentPlan(fee, planId);
      setEditing(null);
      return "Plan de paiement retiré.";
    });
  };

  return (
    <div className="space-y-6" ref={topRef}>
      {notice && (
        <div
          role={notice.tone === "error" ? "alert" : "status"}
          className={`space-y-1 rounded-md border px-4 py-3 text-sm ${notice.tone === "error" ? "border-red-400 text-red-700 dark:text-red-400" : "border-emerald-500"}`}
        >
          {notice.lines.map((line) => (
            <p key={line}>{line}</p>
          ))}
        </div>
      )}
      {!canEdit && <p className="rounded-md border px-4 py-3 text-sm">Lecture seule : l&apos;administrateur ne modifie ni ne publie les frais.</p>}

      {canEdit && refs && editing && (
        <FeeForm
          key={editing === "new" ? "new" : `${editing.id}-${editing.etag}`}
          fee={editing === "new" ? null : editing}
          programmes={refs.programmes}
          specialities={refs.specialities}
          onCancel={() => setEditing(null)}
          onSaved={(saved) => {
            setEditing(null);
            setNotice({ tone: "success", lines: [`Brouillon enregistré : ${label(saved)}, total ${formatMoney(saved.annual_total)}. Il reste à le publier.`] });
            reload();
          }}
        />
      )}
      {canEdit && (
        <FeeImport
          onImported={(text) => {
            setNotice({ tone: "success", lines: [text] });
            setEditing(null);
            reload();
          }}
        />
      )}

      <section aria-label="Grilles de frais" className="space-y-3">
        <div className="flex flex-wrap items-end gap-2">
          <Select
            aria-label="Formation"
            className="w-auto max-w-72"
            value={filters.programme_id ?? ""}
            onChange={(e) => filter({ programme_id: e.target.value })}
          >
            <option value="">Toutes les formations</option>
            {refs?.programmes.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name_fr}
              </option>
            ))}
          </Select>
          <Select
            aria-label="Statut"
            className="w-auto"
            value={filters.publication_status ?? ""}
            onChange={(e) => filter({ publication_status: (e.target.value || undefined) as FeeFilters["publication_status"] })}
          >
            <option value="">Tous les statuts</option>
            {Object.entries(STATUS_LABELS).map(([value, text]) => (
              <option key={value} value={value}>
                {text}
              </option>
            ))}
          </Select>
          <Input
            aria-label="Année universitaire"
            placeholder="Année, ex. 2026-2027"
            className="w-48"
            value={yearText}
            onChange={(e) => {
              setYearText(e.target.value);
              const year = e.target.value.trim();
              if (year === "" || /^\d{4}-\d{4}$/.test(year)) filter({ academic_year: year });
            }}
          />
          {canEdit && (
            <Button className="ml-auto" disabled={busy || !refs} onClick={() => show("new")}>
              <Plus /> Nouvelle grille
            </Button>
          )}
        </div>

        {loadError && (
          <p role="alert" className="text-sm text-red-700 dark:text-red-400">
            {loadError}{" "}
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                reload();
                if (!refs) setRefsVersion((v) => v + 1);
              }}
            >
              Réessayer
            </Button>
          </p>
        )}
        {!data && !loadError && (
          <p className="flex items-center gap-2 py-8 text-sm text-muted-foreground" role="status">
            <Loader2 className="size-4 animate-spin" aria-hidden /> Chargement des frais…
          </p>
        )}
        {data?.items.length === 0 && <p className="py-6 text-sm text-muted-foreground">Aucune grille pour ces critères.</p>}
        {data && data.items.length > 0 && (
          <div className="overflow-x-auto rounded-md border">
            <table className="w-full text-left text-sm">
              <thead className="border-b bg-muted/40 text-xs">
                <tr>
                  {["Formation", "Inscription", "Scolarité", "Autres frais", "Total par an", "Validité", "Statut", ""].map((h) => (
                    <th key={h} scope="col" className="px-3 py-2 font-medium">
                      {h || <span className="sr-only">Actions</span>}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y">
                {data.items.map((fee) => (
                  <FeeRow
                    key={fee.id}
                    fee={fee}
                    refs={refs}
                    actions={
                      canEdit && fee.publication_status !== "archived" ? (
                        <>
                          <Button size="xs" variant="outline" disabled={busy || !refs} onClick={() => edit(fee)}>
                            Modifier
                          </Button>
                          {fee.publication_status === "draft" ? (
                            <>
                              <Button size="xs" disabled={busy} onClick={() => publish(fee)}>
                                Publier
                              </Button>
                              <Button size="xs" variant="ghost" disabled={busy} onClick={() => remove(fee)}>
                                Supprimer
                              </Button>
                            </>
                          ) : (
                            <Button size="xs" variant="ghost" disabled={busy} onClick={() => archive(fee)}>
                              Archiver
                            </Button>
                          )}
                        </>
                      ) : null
                    }
                    onRemovePlan={canEdit && fee.publication_status === "draft" ? removePlan : undefined}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.meta.total_pages > 1 && (
          <div className="flex items-center gap-3 text-sm">
            <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage(page - 1)}>
              Précédent
            </Button>
            Page {page} sur {data.meta.total_pages}
            <Button size="sm" variant="outline" disabled={page >= data.meta.total_pages} onClick={() => setPage(page + 1)}>
              Suivant
            </Button>
          </div>
        )}
      </section>
    </div>
  );
}

function FeeRow({
  fee,
  refs,
  actions,
  onRemovePlan,
}: {
  fee: FeeSchedule;
  refs: Refs | null;
  actions: ReactNode;
  onRemovePlan?: (fee: FeeSchedule, planId: string, label: string) => void;
}) {
  const programme = refs?.programmes.find((p) => p.id === fee.programme_id);
  const speciality = refs?.specialities.find((s) => s.id === fee.speciality_id);
  const details = [
    fee.academic_year,
    fee.speciality_id && (speciality?.name_fr ?? "spécialité"),
    fee.study_year ? `année ${fee.study_year}` : "toutes années",
    CATEGORY_LABELS[fee.student_category],
  ].filter(Boolean);
  return (
    <tr className="align-top">
      <td className="min-w-56 px-3 py-2">
        <p className="font-medium">{programme?.name_fr ?? "…"}</p>
        <p className="text-xs text-muted-foreground">{details.join(" · ")}</p>
        {fee.notes_fr && (
          <p className="mt-1 line-clamp-2 text-xs text-muted-foreground" title={fee.notes_fr}>
            {fee.notes_fr}
          </p>
        )}
        {fee.payment_plans.map((plan) => (
          <p key={plan.id} className="mt-1 text-xs">
            Paiement : {plan.label_fr} ({plan.installments.map((i) => formatMoney(i.amount)).join(" + ") || "sans échéances"})
            {onRemovePlan && (
              <Button size="xs" variant="link" onClick={() => onRemovePlan(fee, plan.id, plan.label_fr)}>
                Retirer
              </Button>
            )}
          </p>
        ))}
      </td>
      <td className="px-3 py-2 whitespace-nowrap">{formatMoney(fee.registration_fee)}</td>
      <td className="px-3 py-2 whitespace-nowrap">
        {formatMoney(fee.tuition_fee)}
        {fee.tuition_per_month && (
          <p className="text-xs text-muted-foreground">
            {formatMoney(fee.tuition_per_month)} × {fee.tuition_months} mois
          </p>
        )}
      </td>
      <td className="px-3 py-2">
        <span className="whitespace-nowrap">{Number(fee.other_fees.amount) ? formatMoney(fee.other_fees) : "—"}</span>
        {fee.other_fees_label_fr && <p className="text-xs text-muted-foreground">{fee.other_fees_label_fr}</p>}
      </td>
      <td className="px-3 py-2 font-medium whitespace-nowrap">{formatMoney(fee.annual_total)}</td>
      <td className="px-3 py-2 text-xs whitespace-nowrap">
        {fee.valid_from ? `du ${formatDate(fee.valid_from)}` : "à remplir"}
        {fee.valid_to && <p>avant le {formatDate(fee.valid_to)}</p>}
      </td>
      <td className="px-3 py-2">
        <Badge variant={fee.publication_status === "published" ? "default" : "outline"}>
          {STATUS_LABELS[fee.publication_status]}
        </Badge>
      </td>
      <td className="px-3 py-2">
        <div className="flex flex-wrap gap-1">{actions}</div>
      </td>
    </tr>
  );
}

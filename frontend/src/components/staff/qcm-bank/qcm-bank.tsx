"use client";

/**
 * Banque de questions du test et critères de notation (SA-78), pour les responsables.
 * Sans critères ni questions validées, aucun candidat ne peut passer son test.
 */
import { useEffect, useState } from "react";
import { Archive, BadgeCheck, ChevronDown, ClipboardList, ListChecks, Plus, Scale, Search } from "lucide-react";
import { Loading } from "@/components/app/loading";
import { Modal } from "@/components/app/modal";
import { Notice, type NoticeContent } from "@/components/app/notice";
import { Segmented } from "@/components/app/segmented";
import { StatTile } from "@/components/app/stat-tile";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { apiErrorFromException, userMessage } from "@/lib/api/errors";
import {
  createQuestion,
  getCriteria,
  listBankProgrammes,
  listQuestions,
  retireQuestion,
  saveCriteria,
  updateQuestion,
  validateQuestion,
  type BankProgramme,
  type Criterion,
  type QcmQuestion,
} from "@/lib/api/qcm-bank";
import { useAuth } from "@/lib/auth/use-auth";
import {
  bankRights,
  countByStatus,
  DIFFICULTY_LABELS,
  filterQuestions,
  QUESTION_STATUS_LABELS,
  totalWeight,
  TYPE_LABELS,
  undefinedCriteria,
  visibleProgrammes,
  type BankFilter,
  type BankRights,
} from "@/lib/qcm/bank";
import { cn } from "@/lib/utils";
import { CriteriaEditor } from "./criteria-editor";
import { QuestionForm } from "./question-form";
import { QuestionAnswer, QuestionMeta } from "./question-view";
import { ReviewMode } from "./review-mode";

const COMMON = "common";
const message = (err: unknown) => userMessage(apiErrorFromException(err));

export function QcmBank() {
  const { user } = useAuth();
  if (!user) return null;
  if (!bankRights(user.roles, false).read) {
    return (
      <Card>
        <CardContent className="text-sm">
          La banque de questions est réservée aux responsables de formation et au responsable des entretiens.
        </CardContent>
      </Card>
    );
  }
  return <Bank key={user.id} roles={user.roles} />;
}

function Bank({ roles }: { roles: readonly string[] }) {
  const [programmes, setProgrammes] = useState<BankProgramme[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listBankProgrammes()
      .then((all) => {
        const visible = visibleProgrammes(all, roles);
        setProgrammes(visible);
        setSelected((current) => current ?? visible[0]?.id ?? COMMON);
      })
      .catch((err) => setError(message(err)));
  }, [roles]);

  if (error) return <Notice notice={{ tone: "error", text: error }} />;
  if (!programmes || !selected) return <Loading />;
  const institutions = [...new Set(programmes.map((p) => p.institution))];
  return (
    <div className="space-y-6">
      <label className="block max-w-xl space-y-1.5 text-sm font-medium">
        <span>Formation</span>
        <Select value={selected} onChange={(e) => setSelected(e.target.value)}>
          {institutions.map((code) => (
            <optgroup key={code} label={code}>
              {programmes
                .filter((p) => p.institution === code)
                .map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
            </optgroup>
          ))}
          <option value={COMMON}>Questions communes à toutes les formations</option>
        </Select>
      </label>
      <ProgrammeBank
        key={selected}
        programmeId={selected === COMMON ? null : selected}
        rights={bankRights(roles, selected === COMMON)}
      />
    </div>
  );
}

interface Data {
  questions: QcmQuestion[];
  /** Questions communes : leurs critères comptent aussi pour la formation. */
  common: QcmQuestion[];
  criteria: Criterion[];
}

async function load(programmeId: string | null): Promise<Data> {
  if (programmeId === null) return { questions: await listQuestions(null), common: [], criteria: [] };
  const [questions, common, criteria] = await Promise.all([
    listQuestions(programmeId),
    listQuestions(null),
    getCriteria(programmeId),
  ]);
  return { questions, common, criteria: criteria.items };
}

const NO_FILTER: BankFilter = { status: "all", type: "", difficulty: "", search: "" };

const STATUS_TILES = [
  { status: "draft", label: "À relire", icon: ClipboardList, tone: "amber" },
  { status: "validated", label: "Validées", icon: BadgeCheck, tone: "emerald" },
  { status: "retired", label: "Retirées", icon: Archive, tone: "neutral" },
] as const;

function ProgrammeBank({ programmeId, rights }: { programmeId: string | null; rights: BankRights }) {
  const [data, setData] = useState<Data | null>(null);
  const [tab, setTab] = useState<"questions" | "criteria">("questions");
  const [reviewing, setReviewing] = useState(false);
  const [filter, setFilter] = useState<BankFilter>(NO_FILTER);
  const [notice, setNotice] = useState<NoticeContent | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<QcmQuestion | "new" | null>(null);
  const [retiring, setRetiring] = useState<QcmQuestion | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let current = true;
    load(programmeId).then(
      (found) => current && setData(found),
      (err) => current && setNotice({ tone: "error", text: message(err) }),
    );
    return () => {
      current = false;
    };
  }, [programmeId, version]);

  if (!data) {
    if (!notice) return <Loading />;
    return (
      <div className="space-y-3">
        <Notice notice={notice} />
        <Button
          size="sm"
          variant="outline"
          onClick={() => {
            setNotice(null);
            setVersion((v) => v + 1);
          }}
        >
          Réessayer
        </Button>
      </div>
    );
  }

  const { questions, criteria } = data;
  const counts = countByStatus(questions);
  const drafts = questions.filter((q) => q.status === "draft");
  const shown = filterQuestions(questions, filter);
  const missing = programmeId ? undefinedCriteria([...questions, ...data.common], criteria) : [];
  const criterionLabel = (key: string | null) => criteria.find((c) => c.key === key)?.label_fr ?? key ?? "Sans critère";
  const criterionOptions = [
    ...criteria.map((c) => ({ key: c.key, label: c.label_fr })),
    ...undefinedCriteria(questions, criteria).map((key) => ({ key, label: programmeId ? `${key} (non défini)` : key })),
  ];

  const replace = (q: QcmQuestion) =>
    setData((d) => d && { ...d, questions: d.questions.map((x) => (x.id === q.id ? q : x)) });

  async function act(action: () => Promise<string>) {
    setBusy(true);
    setNotice(null);
    try {
      setNotice({ tone: "success", text: await action() });
    } catch (err) {
      setNotice({ tone: "error", text: message(err) });
    } finally {
      setBusy(false);
    }
  }

  const validate = (q: QcmQuestion) =>
    void act(async () => {
      replace(await validateQuestion(q.id));
      return "Question validée : elle peut être posée aux candidats.";
    });

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {STATUS_TILES.map(({ status, label, icon, tone }) => (
          <StatTile
            key={status}
            icon={icon}
            label={label}
            tone={tone}
            value={counts[status]}
            active={tab === "questions" && filter.status === status}
            onClick={() => {
              setTab("questions");
              setReviewing(false);
              setFilter((f) => ({ ...f, status: f.status === status ? "all" : status }));
            }}
          />
        ))}
        {programmeId && (
          <StatTile
            icon={Scale}
            label="Critères définis"
            tone={totalWeight(criteria) === 100 ? "emerald" : "amber"}
            value={criteria.length}
            active={tab === "criteria"}
            onClick={() => setTab("criteria")}
          />
        )}
      </div>

      <Notice notice={notice} />
      {missing.length > 0 && tab === "questions" && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-amber-500/50 bg-amber-500/10 px-4 py-3 text-sm">
          <p>
            Critères à définir avant de valider et d&apos;utiliser ces questions : <strong>{missing.join(", ")}</strong>.
          </p>
          <Button size="sm" variant="outline" onClick={() => setTab("criteria")}>
            Voir les critères
          </Button>
        </div>
      )}
      {!rights.write && (
        <p className="rounded-md border px-4 py-3 text-sm text-muted-foreground">
          Lecture seule : ces questions servent aux deux établissements, le responsable des entretiens les gère.
        </p>
      )}

      {programmeId && (
        <Segmented
          label="Contenu"
          value={tab}
          onChange={setTab}
          options={[
            { value: "questions", label: "Questions", count: questions.length },
            { value: "criteria", label: "Critères", count: criteria.length },
          ]}
        />
      )}

      {tab === "criteria" ? (
        <CriteriaEditor
          key={JSON.stringify(criteria)}
          initial={criteria}
          suggestions={missing}
          canEdit={rights.decide}
          busy={busy}
          onSave={(items) =>
            void act(async () => {
              const saved = await saveCriteria(programmeId as string, items);
              setData((d) => d && { ...d, criteria: saved.items });
              return "Critères enregistrés.";
            })
          }
        />
      ) : reviewing ? (
        <ReviewMode
          drafts={drafts}
          criterionLabel={criterionLabel}
          busy={busy}
          onValidate={validate}
          onRetire={setRetiring}
          onEdit={setEditing}
          onExit={() => setReviewing(false)}
        />
      ) : (
        <section aria-label="Questions" className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative min-w-52 flex-1">
              <Search className="pointer-events-none absolute start-3 top-2.5 size-4 text-muted-foreground" aria-hidden />
              <Input
                type="search"
                aria-label="Chercher une question"
                placeholder="Chercher dans l'énoncé ou le thème"
                className="ps-9"
                value={filter.search}
                onChange={(e) => setFilter((f) => ({ ...f, search: e.target.value }))}
              />
            </div>
            <Select
              aria-label="Type"
              className="w-auto"
              value={filter.type}
              onChange={(e) => setFilter((f) => ({ ...f, type: e.target.value as BankFilter["type"] }))}
            >
              <option value="">Tous les types</option>
              {Object.entries(TYPE_LABELS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
            <Select
              aria-label="Difficulté"
              className="w-auto"
              value={filter.difficulty}
              onChange={(e) => setFilter((f) => ({ ...f, difficulty: e.target.value }))}
            >
              <option value="">Toutes difficultés</option>
              {DIFFICULTY_LABELS.map((label, i) => (
                <option key={label} value={i + 1}>
                  {label}
                </option>
              ))}
            </Select>
            {rights.write && (
              <Button variant="outline" onClick={() => setEditing("new")}>
                <Plus /> Nouvelle question
              </Button>
            )}
            {rights.decide && drafts.length > 0 && (
              <Button
                className="bg-violet-600 text-white hover:bg-violet-700"
                onClick={() => {
                  setNotice(null);
                  setReviewing(true);
                }}
              >
                <ListChecks /> Relire ({drafts.length})
              </Button>
            )}
          </div>
          {shown.length === 0 && (
            <p className="py-6 text-sm text-muted-foreground">
              {questions.length === 0 ? "Aucune question pour cette formation." : "Aucune question pour ces filtres."}
            </p>
          )}
          <ul className="space-y-3">
            {shown.map((q) => (
              <QuestionRow
                key={q.id}
                question={q}
                criterionLabel={criterionLabel(q.criterion_key)}
                rights={rights}
                busy={busy}
                onValidate={() => validate(q)}
                onEdit={() => setEditing(q)}
                onRetire={() => setRetiring(q)}
              />
            ))}
          </ul>
        </section>
      )}

      {editing && (
        <Modal
          title={editing === "new" ? "Nouvelle question" : "Corriger la question"}
          description="Elle reste un brouillon jusqu'à sa validation par un responsable."
          onClose={() => setEditing(null)}
        >
          <QuestionForm
            question={editing === "new" ? null : editing}
            criteria={criterionOptions}
            onCancel={() => setEditing(null)}
            onSave={async (body) => {
              if (editing === "new") {
                const created = await createQuestion(programmeId, body);
                setData((d) => d && { ...d, questions: [created, ...d.questions] });
              } else {
                replace(await updateQuestion(editing.id, body));
              }
              setEditing(null);
              setNotice({ tone: "success", text: "Brouillon enregistré. Il reste à le valider." });
            }}
          />
        </Modal>
      )}
      {retiring && (
        <RetireDialog
          question={retiring}
          busy={busy}
          onClose={() => setRetiring(null)}
          onConfirm={(reason) =>
            void act(async () => {
              setRetiring(null);
              replace(await retireQuestion(retiring.id, reason));
              return "Question retirée : elle ne sera plus posée. Les tests déjà passés gardent leur copie.";
            })
          }
        />
      )}
    </div>
  );
}

function QuestionRow({
  question,
  criterionLabel,
  rights,
  busy,
  onValidate,
  onEdit,
  onRetire,
}: {
  question: QcmQuestion;
  criterionLabel: string;
  rights: BankRights;
  busy: boolean;
  onValidate: () => void;
  onEdit: () => void;
  onRetire: () => void;
}) {
  const [open, setOpen] = useState(false);
  const draft = question.status === "draft";
  return (
    <li className="rounded-xl border bg-card shadow-sm transition-shadow hover:shadow-md">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex w-full items-start gap-3 rounded-xl p-4 text-start outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
      >
        <span className="min-w-0 flex-1 space-y-1.5">
          <span className={cn("text-sm font-medium", open ? "block" : "line-clamp-2")}>{question.stem}</span>
          <QuestionMeta question={question} criterionLabel={criterionLabel} />
        </span>
        <Badge variant={question.status === "validated" ? "default" : draft ? "outline" : "secondary"}>
          {QUESTION_STATUS_LABELS[question.status]}
        </Badge>
        <ChevronDown className={cn("mt-0.5 size-4 shrink-0 transition-transform", open && "rotate-180")} aria-hidden />
      </button>
      {open && (
        <div className="space-y-4 border-t p-4 animate-in fade-in motion-reduce:animate-none">
          <QuestionAnswer question={question} />
          <div className="flex flex-wrap gap-2">
            {draft && rights.decide && (
              <Button size="sm" disabled={busy} onClick={onValidate}>
                Valider
              </Button>
            )}
            {draft && rights.write && (
              <Button size="sm" variant="outline" disabled={busy} onClick={onEdit}>
                Corriger
              </Button>
            )}
            {question.status !== "retired" && rights.decide && (
              <Button size="sm" variant="ghost" disabled={busy} onClick={onRetire}>
                {draft ? "Refuser" : "Retirer"}
              </Button>
            )}
          </div>
        </div>
      )}
    </li>
  );
}

function RetireDialog({
  question,
  busy,
  onClose,
  onConfirm,
}: {
  question: QcmQuestion;
  busy: boolean;
  onClose: () => void;
  onConfirm: (reason: string) => void;
}) {
  const [reason, setReason] = useState("");
  return (
    <Modal title="Retirer cette question ?" description="Elle ne pourra plus être remise dans la banque." onClose={onClose}>
      <p className="rounded-md bg-muted p-3 text-sm">{question.stem}</p>
      <label className="block space-y-1.5 text-sm font-medium">
        <span>Motif (facultatif)</span>
        <Textarea rows={2} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
      </label>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Annuler
        </Button>
        <Button variant="destructive" disabled={busy} onClick={() => onConfirm(reason.trim())}>
          Retirer la question
        </Button>
      </div>
    </Modal>
  );
}

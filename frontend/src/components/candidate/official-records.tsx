/**
 * Relevés vérifiés par l'équipe ou extraits d'un document : lecture seule, avec leur provenance.
 * Ils ne passent jamais par le formulaire ni par le `PUT`.
 */
import { Badge } from "@/components/ui/badge";
import type { AcademicRecord } from "@/lib/api/candidate-profile";
import { BAC_SECTION_LABELS } from "@/lib/api/profile-options";
import { displayGrade, subjectLabel } from "@/lib/profile/form";

const SOURCE_LABELS: Record<AcademicRecord["source"], string> = {
  staff_verified: "Vérifié par l'équipe des admissions",
  extracted_from_document: "Extrait d'un document",
  declared: "Déclaré",
};

function title(record: AcademicRecord): string {
  if (record.record_type === "bac") {
    const section = (BAC_SECTION_LABELS as Record<string, string>)[record.bac_section ?? ""] ?? record.bac_section;
    return `Baccalauréat ${section ?? ""}`.trim();
  }
  return [record.diploma_label, record.institution_name].filter(Boolean).join(", ") || "Année d'études";
}

export function OfficialRecords({ records, note }: { records: AcademicRecord[]; note?: string }) {
  if (records.length === 0) return null;
  return (
    <div className="space-y-2">
      <ul className="space-y-2" aria-label="Relevés en lecture seule">
        {records.map((r) => {
          const grades = Object.entries(r.subject_grades);
          return (
            <li key={r.id} className="rounded-md border bg-muted/50 px-3 py-2 text-sm">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-medium">{title(r)}</span>
                <Badge variant="outline">{SOURCE_LABELS[r.source]}</Badge>
              </div>
              <p className="mt-1 text-muted-foreground">
                Année {r.year}
                {r.overall_average !== null && ` · moyenne ${displayGrade(r.overall_average)} / 20`}
              </p>
              {grades.length > 0 && (
                <p className="mt-1 text-xs text-muted-foreground">
                  {grades.map(([key, grade]) => `${subjectLabel(key)} : ${displayGrade(grade)}`).join(" · ")}
                </p>
              )}
            </li>
          );
        })}
      </ul>
      <p className="text-xs text-muted-foreground">
        {note && `${note} `}Lecture seule : si tu vois une erreur, signale-la à l&apos;équipe des admissions.
      </p>
    </div>
  );
}

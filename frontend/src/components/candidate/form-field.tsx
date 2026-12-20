/** Champ de formulaire : label, aide et erreur reliées au contrôle (`aria-describedby`). */
import type { ReactNode } from "react";

/** Identifiant HTML d'un champ, d'après sa clé d'erreur (`bac.year` → `profil-bac-year`). */
export const fieldId = (name: string) => `profil-${name.replaceAll(".", "-")}`;

export interface ControlProps {
  id: string;
  "aria-invalid"?: true;
  "aria-describedby"?: string;
}

export function FieldError({ name, error }: { name: string; error?: string }) {
  if (!error) return null;
  return (
    <p id={`${fieldId(name)}-erreur`} className="text-xs text-red-700 dark:text-red-400">
      {error}
    </p>
  );
}

/** Attributs à poser sur un contrôle pour le relier à son aide et à son erreur. */
export function controlProps(name: string, error?: string, hint?: ReactNode): ControlProps {
  const id = fieldId(name);
  const described = [hint && `${id}-aide`, error && `${id}-erreur`].filter(Boolean).join(" ");
  return { id, "aria-invalid": error ? true : undefined, "aria-describedby": described || undefined };
}

export function FormField({
  name,
  label,
  required = false,
  hint,
  error,
  className,
  children,
}: {
  name: string;
  label: string;
  required?: boolean;
  hint?: ReactNode;
  error?: string;
  className?: string;
  children: (props: ControlProps) => ReactNode;
}) {
  const id = fieldId(name);
  return (
    <div className={className}>
      <div className="space-y-1.5">
        <label htmlFor={id} className="block text-sm font-medium">
          {label}
          {required && <span className="font-normal text-muted-foreground"> (obligatoire)</span>}
        </label>
        {children(controlProps(name, error, hint))}
        {hint && (
          <p id={`${id}-aide`} className="text-xs text-muted-foreground">
            {hint}
          </p>
        )}
        <FieldError name={name} error={error} />
      </div>
    </div>
  );
}

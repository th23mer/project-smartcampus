import { Loader2 } from "lucide-react";

export function Loading() {
  return (
    <p className="flex items-center gap-2 py-8 text-sm text-muted-foreground" role="status">
      <Loader2 className="size-4 animate-spin" aria-hidden /> Chargement…
    </p>
  );
}

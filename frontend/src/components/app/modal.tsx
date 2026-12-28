"use client";

/** Fenêtre (centrée) ou panneau latéral : focus gardé à l'intérieur, Échap pour fermer (Radix). */
import type { ReactNode } from "react";
import { X } from "lucide-react";
import { Dialog } from "radix-ui";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function Modal({
  title,
  description,
  side = false,
  onClose,
  children,
}: {
  title: string;
  description?: ReactNode;
  /** Panneau sur le côté, pour lire un détail sans quitter la liste. */
  side?: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  return (
    <Dialog.Root open onOpenChange={(open) => !open && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/40 animate-in fade-in motion-reduce:animate-none" />
        <Dialog.Content
          {...(description ? {} : { "aria-describedby": undefined })}
          className={cn(
            "fixed z-50 flex flex-col gap-4 overflow-y-auto border bg-card p-6 text-card-foreground shadow-xl outline-none animate-in fade-in motion-reduce:animate-none",
            side
              ? "inset-y-0 end-0 w-full max-w-lg slide-in-from-right-8"
              : "start-1/2 top-1/2 max-h-[90vh] w-[calc(100%-2rem)] max-w-2xl -translate-x-1/2 -translate-y-1/2 rounded-xl rtl:translate-x-1/2",
          )}
        >
          <div className="flex items-start justify-between gap-4">
            <div className="space-y-1">
              <Dialog.Title className="text-lg font-semibold">{title}</Dialog.Title>
              {description && (
                <Dialog.Description className="text-sm text-muted-foreground">{description}</Dialog.Description>
              )}
            </div>
            <Dialog.Close asChild>
              <Button size="icon-sm" variant="ghost" aria-label="Fermer">
                <X />
              </Button>
            </Dialog.Close>
          </div>
          {children}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

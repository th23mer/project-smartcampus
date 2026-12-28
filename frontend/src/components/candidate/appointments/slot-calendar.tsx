"use client";

/** Calendrier du mois : les jours qui ont un créneau libre, puis les heures du jour choisi. */
import { useState } from "react";
import { ChevronLeft, ChevronRight, MapPin, Video } from "lucide-react";
import { Button } from "@/components/ui/button";
import { MODE_LABELS, type Slot } from "@/lib/api/appointments";
import { monthGrid, monthLabel, shiftMonth, slotsByDay, WEEKDAYS } from "@/lib/appointments/calendar";
import { tunisDayKey, tunisLongDay, tunisTime } from "@/lib/dates/tunis";
import { cn } from "@/lib/utils";

export function SlotCalendar({
  slots,
  selected,
  onSelect,
}: {
  /** Au moins un créneau. */
  slots: Slot[];
  selected: Slot | null;
  onSelect: (slot: Slot) => void;
}) {
  const days = slotsByDay(slots);
  const keys = [...days.keys()];
  const [day, setDay] = useState(keys[0]);
  const [month, setMonth] = useState(keys[0].slice(0, 7));
  const firstMonth = keys[0].slice(0, 7);
  const lastMonth = keys[keys.length - 1].slice(0, 7);
  const today = tunisDayKey(new Date());
  const times = days.get(day) ?? [];

  return (
    <div className="grid gap-6 md:grid-cols-[1fr_1fr]">
      <div>
        <div className="mb-3 flex items-center justify-between">
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label="Mois précédent"
            disabled={month <= firstMonth}
            onClick={() => setMonth(shiftMonth(month, -1))}
          >
            <ChevronLeft className="rtl:rotate-180" />
          </Button>
          <p className="text-sm font-medium first-letter:uppercase" aria-live="polite">
            {monthLabel(month)}
          </p>
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label="Mois suivant"
            disabled={month >= lastMonth}
            onClick={() => setMonth(shiftMonth(month, 1))}
          >
            <ChevronRight className="rtl:rotate-180" />
          </Button>
        </div>
        <div className="grid grid-cols-7 gap-1 text-center text-xs text-muted-foreground" aria-hidden>
          {WEEKDAYS.map((d) => (
            <span key={d} className="py-1">
              {d}
            </span>
          ))}
        </div>
        <div className="grid grid-cols-7 gap-1">
          {monthGrid(month).map((key, i) => {
            if (!key) return <span key={`vide-${i}`} />;
            const count = days.get(key)?.length ?? 0;
            const active = key === day;
            return (
              <button
                key={key}
                type="button"
                disabled={count === 0}
                aria-pressed={active}
                aria-label={`${tunisLongDay(`${key}T12:00:00Z`)}, ${count} créneau${count > 1 ? "x" : ""}`}
                onClick={() => setDay(key)}
                className={cn(
                  "relative flex aspect-square items-center justify-center rounded-md text-sm tabular-nums transition-colors outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50",
                  count === 0 && "text-muted-foreground/50",
                  count > 0 && !active && "bg-sky-600/10 font-medium hover:bg-sky-600/20",
                  active && "bg-sky-600 font-medium text-white",
                  key === today && "ring-1 ring-foreground/30",
                )}
              >
                {Number(key.slice(-2))}
              </button>
            );
          })}
        </div>
      </div>
      <div key={day} className="animate-in fade-in motion-reduce:animate-none">
        <p className="mb-3 text-sm font-medium first-letter:uppercase">{tunisLongDay(`${day}T12:00:00Z`)}</p>
        <ul className="grid gap-2">
          {times.map((slot) => {
            const active = slot.id === selected?.id;
            const Icon = slot.mode === "online" ? Video : MapPin;
            return (
              <li key={slot.id}>
                <button
                  type="button"
                  aria-pressed={active}
                  onClick={() => onSelect(slot)}
                  className={cn(
                    "flex w-full items-center justify-between gap-3 rounded-lg border px-3 py-2.5 text-start text-sm transition-colors outline-none hover:border-sky-600/50 focus-visible:ring-[3px] focus-visible:ring-ring/50",
                    active && "border-sky-600 bg-sky-600/5 ring-1 ring-sky-600",
                  )}
                >
                  <span className="font-medium tabular-nums">
                    {tunisTime(slot.starts_at)} – {tunisTime(slot.ends_at)}
                  </span>
                  <span className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
                    <Icon className="size-3.5 shrink-0" aria-hidden />
                    <span className="truncate">{slot.location ?? MODE_LABELS[slot.mode]}</span>
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
        <p className="mt-3 text-xs text-muted-foreground">Heures de Tunis.</p>
      </div>
    </div>
  );
}

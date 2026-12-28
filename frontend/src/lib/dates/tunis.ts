/** Dates affichées à l'heure de Tunis, quel que soit le fuseau du navigateur. */
const TIME_ZONE = "Africa/Tunis";

function formatter(options: Intl.DateTimeFormatOptions, locale = "fr-FR") {
  const format = new Intl.DateTimeFormat(locale, { timeZone: TIME_ZONE, ...options });
  return (value: string | Date) => format.format(new Date(value));
}

/** « 09:30 » */
export const tunisTime = formatter({ hour: "2-digit", minute: "2-digit" });
/** « mardi 5 janvier » */
export const tunisLongDay = formatter({ weekday: "long", day: "numeric", month: "long" });
/** « 5 janv. 2027 » */
export const tunisDate = formatter({ day: "numeric", month: "short", year: "numeric" });
/** « 2027-01-05 », pour comparer et regrouper des jours. */
export const tunisDayKey = formatter({ year: "numeric", month: "2-digit", day: "2-digit" }, "en-CA");

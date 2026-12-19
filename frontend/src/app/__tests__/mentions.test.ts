import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const read = (path: string) =>
  readFileSync(new URL(path, import.meta.url), "utf8").replaceAll("&apos;", "'");

describe("mentions de l'application", () => {
  it.each(["../layout.tsx", "../(public)/layout.tsx"])("%s annonce le catalogue officiel", (path) => {
    const source = read(path);
    expect(source).not.toContain("données fictives");
    expect(source.toLowerCase()).toContain(
      "catalogue issu des sites officiels de l'iit et de l'isb, projet pédagogique, décisions officielles prises par un humain",
    );
  });
});

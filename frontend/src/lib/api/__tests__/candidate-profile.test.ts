import { afterEach, describe, expect, it, vi } from "vitest";
import { getMyProfile } from "../candidate-profile";

const error = (status: number, code: string) =>
  Response.json({ error: { code, message: "x", details: null, request_id: "r" } }, { status });

afterEach(() => vi.unstubAllGlobals());

describe("lecture du profil", () => {
  it("404 : pas encore de profil, ce n'est pas une erreur", async () => {
    vi.stubGlobal("fetch", async () => error(404, "NOT_FOUND"));
    await expect(getMyProfile()).resolves.toBeNull();
  });

  it("toute autre erreur est levée : un formulaire vide effacerait le profil", async () => {
    vi.stubGlobal("fetch", async () => error(500, "INTERNAL_ERROR"));
    await expect(getMyProfile()).rejects.toMatchObject({ status: 500 });
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("réseau coupé");
    });
    await expect(getMyProfile()).rejects.toMatchObject({ code: "NETWORK_ERROR" });
  });
});

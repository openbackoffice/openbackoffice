import { describe, it, expect } from "vitest";
import { signInErrorMessage, NETWORK_MESSAGE, SERVER_MESSAGE } from "./signInError";

/** Shape of what axios hands a caller when the server answered. */
function httpError(status: number, data?: unknown) {
  return { response: { status, data } };
}

describe("signInErrorMessage", () => {
  describe("the screen stays silent only for a timeout", () => {
    // Both codes, because api.ts accepts both on purpose: axios reports
    // ECONNABORTED by default and ETIMEDOUT with `clarifyTimeoutError` on.
    it.each(["ECONNABORTED", "ETIMEDOUT"])(
      "returns null for %s so the central toast is not duplicated",
      (code) => {
        expect(signInErrorMessage({ code }, "fallback")).toBeNull();
      },
    );
  });

  describe("transport failures are told apart from credentials", () => {
    it("names the connection when nothing answered at all", () => {
      expect(signInErrorMessage({ message: "Network Error" }, "fallback")).toBe(
        NETWORK_MESSAGE,
      );
    });

    it("treats a Cloudflare 530 as the server, not the password", () => {
      // The exact 2026-08-24 shape: the tunnel answers with an HTML body, so
      // there is no `detail` to read and only the status carries meaning.
      expect(
        signInErrorMessage(httpError(530, "<html>Error 1033</html>"), "fallback"),
      ).toBe(SERVER_MESSAGE);
    });

    it.each([500, 502, 503])("treats %i as the server", (status) => {
      expect(signInErrorMessage(httpError(status), "fallback")).toBe(SERVER_MESSAGE);
    });

    it("prefers the server branch over a 5xx body that has a detail", () => {
      // "Internal Server Error" as a sentence to the user says nothing about
      // what to do; the status already said everything that is known.
      expect(
        signInErrorMessage(
          httpError(500, { detail: "Internal Server Error" }),
          "fallback",
        ),
      ).toBe(SERVER_MESSAGE);
    });
  });

  describe("the server's own sentence reaches the user", () => {
    it("passes the lockout through WITH its waiting time", () => {
      const detail = "Too many sign-in attempts from this device. Try again in 3 minutes.";
      expect(signInErrorMessage(httpError(429, { detail }), "fallback")).toBe(detail);
    });

    it("passes a deactivated account through", () => {
      const detail = "This account has been deactivated";
      expect(signInErrorMessage(httpError(401, { detail }), "fallback")).toBe(detail);
    });

    it("passes the TOTP step's own distinctions through", () => {
      const detail = "This sign-in has expired";
      expect(signInErrorMessage(httpError(401, { detail }), "Incorrect code")).toBe(
        detail,
      );
    });
  });

  describe("the credentials boundary holds", () => {
    // ⚠️ The point of this block. `/auth/login` answers an unknown address and
    // a wrong password identically, so this function must too. If the endpoint
    // is ever changed to say something different for the two, this test keeps
    // passing while the leak lands in the UI — the guarantee lives in
    // backend/app/api/v1/auth.py (SEC-A-04) and in the tenant/auth suite there.
    // What this pins is that the UI adds no distinction of its own.
    it("says the same thing for an unknown address and a wrong password", () => {
      const serverAnswer = httpError(401, { detail: "Incorrect email or password" });
      const unknownAddress = signInErrorMessage(serverAnswer, "fallback");
      const wrongPassword = signInErrorMessage(serverAnswer, "fallback");
      expect(unknownAddress).toBe(wrongPassword);
      expect(unknownAddress).toBe("Incorrect email or password");
    });

    it("falls back when a 401 carries no sentence", () => {
      expect(signInErrorMessage(httpError(401), "Invalid email or password")).toBe(
        "Invalid email or password",
      );
    });
  });

  describe("malformed bodies never reach the screen", () => {
    it("falls back when detail is an array (FastAPI validation)", () => {
      // Rendering this directly is how "[object Object]" gets in front of a user.
      const detail = [{ loc: ["body", "username"], msg: "field required" }];
      expect(signInErrorMessage(httpError(422, { detail }), "fallback")).toBe(
        "fallback",
      );
    });

    it.each([{ detail: "" }, { detail: "   " }, { detail: null }, {}, null])(
      "falls back for an empty or absent detail (%o)",
      (data) => {
        expect(signInErrorMessage(httpError(400, data), "fallback")).toBe("fallback");
      },
    );
  });
});

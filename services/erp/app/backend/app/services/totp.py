"""TOTP mechanics (Session SEC-2FA): RFC-6238 codes, recovery codes, QR.

Everything stateless lives here; the endpoints in api/v1/auth.py own the
database rows. Three properties this module is responsible for, because they
are easy to lose in an endpoint rewrite:

  * **A code is one-time.** `verify_totp` returns the matched TIME-STEP
    COUNTER and refuses anything at or below the caller-supplied high-water
    mark, so a shoulder-surfed code cannot be replayed inside its own
    30-second window. RFC 6238 §5.2 asks for exactly this.
  * **±1 step of clock drift is tolerated, no more.** The window covers a
    phone that is up to 30 s off from the box (the box runs NTP; phones
    usually do). A wider window would multiply what one guess tests.
  * **Comparisons are constant-time** (`hmac.compare_digest`), same reason
    the refresh-token compare is.

Recovery codes: ten per set, `XXXXX-XXXXX`, from an alphabet without
0/O/1/I/L so a code read aloud over a phone call survives the trip. 31^10
is ~50 bits — unguessable behind the 5-per-15-minutes throttle, and sha256
in the table is the same treatment reset tokens get (D175).
"""
import hmac
import secrets
import time

import pyotp
import qrcode
import qrcode.image.svg

TOTP_ISSUER = "OpenBackoffice"
TOTP_STEP_SECONDS = 30
#: Accepted drift, in steps, in each direction.
TOTP_DRIFT_STEPS = 1

#: No 0/O, no 1/I/L — every character survives handwriting and phone calls.
RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
RECOVERY_CODE_COUNT = 10
RECOVERY_GROUP_LEN = 5
#: What ONE code looks like once separators and case are stripped.
RECOVERY_NORMALIZED_LEN = RECOVERY_GROUP_LEN * 2


def generate_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, account_email: str) -> str:
    """The otpauth:// URI authenticator apps understand. The QR below encodes
    exactly this string; showing both lets a user without a camera type it."""
    return pyotp.TOTP(secret).provisioning_uri(
        name=account_email, issuer_name=TOTP_ISSUER
    )


def qr_svg(uri: str) -> str:
    """Server-rendered SVG so the frontend needs no QR dependency. The SVG
    carries no more secret than the JSON body it travels in — the URI IS the
    payload either way."""
    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    return img.to_string().decode("utf-8")


def current_counter(now: float | None = None) -> int:
    return int((now if now is not None else time.time()) // TOTP_STEP_SECONDS)


def verify_totp(
    secret: str, code: str, last_counter: int | None, now: float | None = None
) -> int | None:
    """Return the matched time-step counter, or None.

    `last_counter` is the replay high-water mark: any counter at or below it
    is refused even with the right digits. Callers persist the returned value.
    """
    code = code.strip().replace(" ", "")
    if not (code.isdigit() and len(code) == 6):
        return None
    totp = pyotp.TOTP(secret)
    base = current_counter(now)
    for offset in (-TOTP_DRIFT_STEPS, 0, TOTP_DRIFT_STEPS):
        counter = base + offset
        if counter < 0:
            continue
        if last_counter is not None and counter <= last_counter:
            continue
        if hmac.compare_digest(totp.generate_otp(counter), code):
            return counter
    return None


def matches_ignoring_replay(secret: str, code: str, now: float | None = None) -> bool:
    """Would this code be valid if it had never been used?

    Exists for ONE purpose: telling somebody "that code has already been used,
    wait for the next one" instead of "incorrect code". Signing in again within
    thirty seconds of signing out is an ordinary Tuesday with the FB1 auto-logout,
    and a correct code that comes back as "incorrect" is how people conclude the
    second factor is broken and ask for it to be taken off.

    It is not an oracle: to reach this branch a caller must already produce a
    code valid for the current window, which means they already hold the secret.
    """
    return verify_totp(secret, code, None, now) is not None


def looks_like_totp_code(raw: str) -> bool:
    """Six digits = TOTP, anything else is tried as a recovery code. The two
    alphabets cannot collide: recovery codes never contain 0 or 1 and are ten
    characters long."""
    stripped = raw.strip().replace(" ", "")
    return stripped.isdigit() and len(stripped) == 6


def generate_recovery_codes(n: int = RECOVERY_CODE_COUNT) -> list[str]:
    codes = []
    for _ in range(n):
        raw = "".join(
            secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_GROUP_LEN * 2)
        )
        codes.append(f"{raw[:RECOVERY_GROUP_LEN]}-{raw[RECOVERY_GROUP_LEN:]}")
    return codes


def normalize_recovery_code(raw: str) -> str:
    """What the user typed, minus everything that is presentation: case,
    spaces, dashes. `O`/`I`/`L` are NOT mapped to digits — they simply never
    appear in a generated code, so a code containing them is just wrong."""
    return "".join(ch for ch in raw.upper() if ch.isalnum())


def looks_like_more_than_one_code(raw: str) -> bool:
    """Did the caller paste their whole list instead of one code?

    the operator hit this in the first walkthrough (2026-08-08) and it is entirely the
    UI's fault: the panel offers a "Copy" button that hands over all ten codes,
    and the obvious next move is to paste that into the login field. A single-line
    input joins the lines with spaces, so what lands there reads as

        BHTPB-7EVGY DP6XJ-8FP4X 76TAC-UR84H …

    — which he described as "a dash every second block". Normalisation then turns
    it into one 100-character string that matches nothing, and the answer was the
    same flat "Incorrect code" a wrong code gets. Two honest attempts, no way to
    tell what was wrong.

    **Detecting it must not turn into trying them all.** Splitting the paste and
    testing each candidate would let one request test ten secrets, which is
    exactly the budget the five-attempt lockout exists to enforce. So this only
    recognises the SHAPE and says so; it never gets closer to a match.
    """
    return len(normalize_recovery_code(raw)) > RECOVERY_NORMALIZED_LEN

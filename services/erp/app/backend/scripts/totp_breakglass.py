"""Break-glass CLI: remove two-factor authentication from ONE account.

Runs inside the backend container, against the live database. The logic lives in
`app.services.totp_breakglass` — this file is the terminal in front of it, and
that split is why the self-service "turn it off" button and this script cannot
drift into clearing different things.

Usage (the procedure in docs/recovery.md wraps this; follow that, not memory):

    docker compose -f docker-compose.prod.yml exec -T backend \
        python -m scripts.totp_breakglass someone@example.com

Add --dry-run to see what it would say without writing anything.

There is no --all and there never should be: the point of having no admin reset
button in the product is that no single action can strip every second factor at
once. A flag here would rebuild exactly that, one SSH session away.
"""
import argparse
import asyncio
import sys


async def main() -> int:
    parser = argparse.ArgumentParser(
        description="Remove TOTP from one account (break-glass)."
    )
    parser.add_argument("email", help="The account's sign-in address")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would happen; change nothing.",
    )
    args = parser.parse_args()

    from sqlmodel import select

    from app.core.database import AsyncSessionLocal
    from app.models.user import User
    from app.services.totp_breakglass import clear_totp_for_email

    async with AsyncSessionLocal() as session:
        if args.dry_run:
            user = (
                await session.exec(select(User).where(User.email == args.email))
            ).first()
            if not user:
                print(f"[dry-run] No account found for {args.email}.")
                return 1
            if not user.totp_enabled_at:
                print(
                    f"[dry-run] {args.email} does not have two-factor "
                    "authentication on. Nothing would change."
                )
                return 1
            print(
                f"[dry-run] Would remove two-factor authentication from "
                f"{args.email} (user {user.id}, on since "
                f"{user.totp_enabled_at:%Y-%m-%d %H:%M} UTC)."
            )
            return 0

        result = await clear_totp_for_email(args.email, session)
        print(result["message"])
        return 0 if result["cleared"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

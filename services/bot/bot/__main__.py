"""Entry point: `python -m bot` inside the bot container."""
from __future__ import annotations

import logging
import os
import sys

from bot import telegram
from bot.erp import Erp
from bot.runner import Runner
from bot.store import Store


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(message)s")
    # The state file holds the users' read tokens: 600, in a 700 directory.
    os.umask(0o077)
    secret = os.environ.get("MESSENGER_BOT_SECRET", "")
    if len(secret) < 32:
        raise SystemExit("MESSENGER_BOT_SECRET is missing; the installer writes it into the instance's .env")
    state_dir = os.environ.get("BOT_STATE_DIR", "/state")
    token = os.environ.get("BOT_TELEGRAM_TOKEN", "").strip()
    runner = Runner(
        erp=Erp(os.environ.get("BOT_ERP_URL", "http://backend:8000"), secret),
        store=Store(os.path.join(state_dir, "bot.db")),
        tg=telegram.Telegram(token) if token else None,
    )
    logging.getLogger("bot").info(
        "started; messenger token %s; silent until the ERP says the channel is armed",
        "present" if token else "not set (./install.sh bot token DIR)",
    )
    while True:
        runner.tick()


if __name__ == "__main__":
    main()

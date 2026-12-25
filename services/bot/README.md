# services/bot

**Purpose.** The ERP from a phone: the people of an instance ask in Telegram and get what
they would see in the ERP (their tasks, the calendar, invoices falling due, the next
guests, a contact), plus a morning list of what is due at the time each person sets in the
ERP. A question in their own words goes to the ERP, which plans it, reads with the
person's rights and answers; the bot shows each step while it works. Read-only, except one
thing: a voice message (or a typed note) after a meeting becomes a CRM draft (contact, note, next steps), saved
only when the person taps *Save* under it. Setup for an operator:
`docs/operator-guide.md`, section 14; how it is built: `docs/ARCHITECTURE.md`, "The
messenger bot".

| File | What it is |
|---|---|
| `bot/core.py` | messenger-neutral: what a message or a button does, the refusals, the reminders |
| `bot/capabilities.py` | each question the bot answers: its ERP route, its module, how it prints the answer |
| `bot/telegram.py` | the Telegram adapter: long polling, private chats, inline buttons |
| `bot/runner.py` | the loop: heartbeat to the ERP, silent while unarmed, polling while armed |
| `bot/erp.py`, `bot/net.py` | the ERP's API and plain HTTP with JSON (IPv4 addresses tried first) |
| `bot/store.py` | the bot's state file: which account holds which token |
| `compose.yml` | the container, a third compose file of the instance's stack |
| `env.map` | the bot's lines of the instance's `.env` |
| `service.conf` | the pinned image |
| `tests/` | unit tests, standard library only, run by `tests/run.sh` |

Rules the code keeps, each held by a test:

- every read goes out with the token of the person who asked;
- a module the person does not hold is refused, whether the menu knows it or the ERP says so;
- no connection to the messenger while the channel is not armed, or while the ERP does not answer;
- no message in a group chat;
- no token in a log line or an error text;
- no AI call in the bot: a free question is sent to the ERP, which calls the model through its
  own AI client (limit, cost log, arming); the bot only shows the steps and the answer;
- one open question per person; a question the ERP does not finish in 30 minutes is given up.
- a voice draft is saved only by a tap on its own card: the bot sends the chat, account and
  message the tap came from and the draft's nonce, never any text, and the ERP checks all four;
- the audio of a voice message goes from the messenger to the ERP on the same machine, nowhere else.

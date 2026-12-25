"""NI-1: the bot's own values move from the code into the bot's database.

Revision ID: d1f4a2c7e9b3
Revises: b7d41e0c92af
Create Date: 2026-09-25

WHY
---
NI-0 measured what a fresh installation built from the repo gets: code defaults
that name tenant B (`brevo_tenant_key`, `content_tenant_key`, the tenant B blog as
style corpus, tenant B as certificate letterhead), an invitation mail that points
at `https://192.0.2.10:9443` and tells the reader to ask the operator, and two AI
rows aimed at the bot's Ollama. the operator, NI-0 N1: a fresh installation never
gets tenant B or tenant A data from the repo.

NI-1 empties those defaults in the code. This migration keeps the bot exactly
where it was by writing the same values into ITS database — and only there.

THE CONDITION
-------------
"There is a tenant named `tenant B`" is the marker for the bot (and for the operator’s
dev database, which is a copy of it). The same test `b3e1d7a45f92` and
`e8d1c37a49f5` already use, and it has the property that matters: on a fresh
installation the migrations run BEFORE any tenant exists, so the condition is
false by construction and nothing is written.

  the bot / dev copy : four instance values + the invitation text written
                       (the invitation only where no text of its own is stored)
  fresh installation : nothing written; the two AI rows `c7a4e91f2b58` inserted
                       with the bot's Ollama address are removed again, as long
                       as nobody changed them

`c7a4e91f2b58` itself is not edited: it has run on the bot, and a migration that
has run is history, not a draft.
"""
from alembic import op
import sqlalchemy as sa

revision = "d1f4a2c7e9b3"
down_revision = "b7d41e0c92af"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"

#: What the code defaults were until NI-1 — the bot's values.
INSTANCE_VALUES = {
    "brevo_tenant_key": "tenant B",
    "content_tenant_key": "tenant B",
    "content_style_site_path": "/knowledge/raw/website/tenant-b.example/blog",
    "certificate_brand_tenant": "tenant B",
}

#: Written by `c7a4e91f2b58` on every database; wrong everywhere but the bot.
OLD_OLLAMA_ROWS = (("collaboration_chat", "gemma3:12b"), ("embedding", "bge-m3"))
OLD_OLLAMA_BASE_URL = "http://192.0.2.10:11434/v1"

#: The invitation text as the repo suggested it until NI-1 (the operator, 2026-08-03),
#: byte for byte. the bot sends it unless it has stored its own.
INSTANCE_A_INVITATION_BODY = """\
<p>Hi {{name}},</p>

<p>You are invited as a team member for our self-hosted business software.
Here is how it works.</p>

<h2>Getting in</h2>

<p><strong>Address:</strong> <a href="https://192.0.2.10:9443">https://192.0.2.10:9443</a></p>

<p>It works on the house wifi only. There is no address that reaches it from
outside yet. the operator is working on it, but for now you need to be on the in-house
LAN or WLAN to reach it.</p>

<p><strong>The certificate warning on the first visit is expected.</strong> The
machine issues its own certificate because it has no public address, so your
browser has no way to vouch for it. Choose "Advanced", then "Continue anyway".
You do this once per browser and it stays quiet afterwards.</p>

<p>If you would rather not see the warning at all, ask the operator for the
certificate file: he can send you <code>bf2-root.crt</code>. On Windows, open
PowerShell as administrator and run
<code>Import-Certificate -FilePath "C:\\path\\to\\bf2-root.crt"
-CertStoreLocation Cert:\\LocalMachine\\Root</code>, then restart the browser
completely. Firefox keeps its own store: Settings, Privacy and Security,
Certificates, View Certificates, Authorities, Import. This is optional; clicking
through the warning once does the same job for everyday use.</p>

<p><strong>Your password is yours.</strong> The link at the end of this mail
lets you choose it, and it is good for seven days. Nobody else sets it, and
nobody else, the operator included, can read it.</p>

<p><strong>Forgotten it?</strong> "Forgot password?" on the sign-in page mails
you a fresh link, good for one hour.</p>

<h2>What the system does</h2>

<p>We have multiple modules, custom built for our operations:</p>

<ul>
<li><strong>Streams</strong> and <strong>Board</strong> for communication and task management. Less friction, and fewer external messengers.</li>
<li>A <strong>mailbox</strong> for our shared info@ addresses, and optionally for your personal address.</li>
<li>A <strong>rentals</strong> module for guest and rental management.</li>
<li>A <strong>CRM</strong> module to manage contacts and follow-ups.</li>
<li>A <strong>finance</strong> module with incoming and outgoing invoices. It reads invoices and creates contacts.</li>
<li>A <strong>staff</strong> module for our employees: contracts, documents, absence and leave management.</li>
<li>A <strong>point of sale</strong> module for selling goods and services. Beta, but ready if needed.</li>
<li>A <strong>knowledge</strong> module that syncs to our OneDrive and keeps a machine-readable version of it locally.</li>
</ul>

<p>And, most importantly, an underlying intelligence infrastructure that knows
our company information. Privately hosted on our local machine, running local
models, and routing through an API only where more powerful models are needed.</p>

<p>A missing menu entry is a right you were not given, not a bug. Ask the operator if
you want full access. POS and Knowledge, for example, are switched off for a
more concise first experience.</p>

<h2>When the system is awake</h2>

<p>The machine runs from 08:00 to 23:00. Between 23:00 and 08:00 it is switched
off: the address does not answer, no mail is fetched, no guest mail goes out,
and the assistant in Streams does not reply. This is normal and not a fault.</p>

<p>Nothing is lost overnight. The jobs that should have run catch up when the
machine comes back in the morning.</p>

<p>If the address does not answer during the day, tell the operator directly. Streams
runs on the same machine, so it is not the place to report that the machine is
down.</p>

<h2>Three things worth noting</h2>

<p><strong>Pinning a file into a channel shares it.</strong> When you pin a
document, an invoice, or a knowledge base file or folder to a Streams channel,
every member of that channel can read it and the assistant can quote from it,
whether or not they would otherwise have access to that module. Pinning is an
act of sharing, not of bookmarking. If something should stay narrow, keep it out
of a channel or use a private one.</p>

<p><strong>Deleting a mail in a shared mailbox deletes it for everybody.</strong>
The company mailboxes, someone@example.com and someone@example.com, are shared:
read, unread and deleted are properties of the mail itself, not of your view of
it. The way back is the Trash, which restores the mail for everyone as well. A
mailbox you add under Settings, Profile is yours alone and behaves the way you
expect.</p>

<p><strong>Your dashboard is only yours.</strong> The tiles, their order and
their width are saved per account. Rearranging them changes nothing for anyone
else, so experiment freely.</p>

<h2>When something is not right</h2>

<p>Put it in the Streams channel. It keeps the report, the answer and the fix in
one place, so the next person who hits the same thing finds the thread instead
of asking again.</p>

<p>Three things make a report useful:</p>

<ol>
<li>which screen you were on,</li>
<li>what you did,</li>
<li>what happened instead of what you expected.</li>
</ol>

<p>A screenshot covers the first two. Every screen has a camera button that lets
you capture an area, draw on it, and post it straight into a channel.</p>

<h2>One system, two companies: tenant A and tenant B</h2>

<p>Some screens show one company at a time and carry their own picker (Finance,
Staff, the till). Others show both at once and mark every row with a coloured
badge: blue is tenant A, orange is tenant B.</p>

<h2>Customize your experience</h2>

<p>Text too small? Settings, Profile, Appearance. Light or dark, four sizes,
saved to your account, so the setting follows you to another computer. On a
phone the size is always 100%, because there every larger step costs more room
than it gains in legibility.</p>

<p>One last thing: some features work on desktop only. The built-in screenshot
tool, for example, does not work on every mobile device. For reading and looking
things up, a phone is fine; for the full experience we recommend a desktop
computer.</p>

<p>If anything is unclear, the operator is happy to help. We have just gone live, so
there will be glitches and bugs. But together we are making this system our main
collaborative tool, so please help improve it by posting feedback and reports in
the dedicated Streams channel.</p>
"""


def upgrade() -> None:
    conn = op.get_bind()
    for key, value in INSTANCE_VALUES.items():
        conn.execute(
            sa.text(
                "INSERT INTO app_settings (key, value, updated_at) "
                f"SELECT :key, :value, now() WHERE {MARKER} "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"key": key, "value": value},
        )

    # Only where the installation has no text of its own. An empty stored body
    # falls back to the suggestion (invitation_template.resolve), so it counts
    # as "none" here too — otherwise the bot would switch to the new neutral
    # suggestion without anybody deciding that.
    conn.execute(
        sa.text(
            "INSERT INTO app_settings (key, value, updated_at) "
            f"SELECT 'invitation_email_body', :body, now() WHERE {MARKER} "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now() "
            "WHERE app_settings.value IS NULL OR btrim(app_settings.value) = ''"
        ),
        {"body": INSTANCE_A_INVITATION_BODY},
    )

    for task, model in OLD_OLLAMA_ROWS:
        conn.execute(
            sa.text(
                "DELETE FROM ai_task_configs "
                "WHERE task = :task AND base_url = :base_url AND model = :model "
                "AND COALESCE(api_key_enc, '') = '' "
                f"AND NOT {MARKER}"
            ),
            {"task": task, "base_url": OLD_OLLAMA_BASE_URL, "model": model},
        )


def downgrade() -> None:
    conn = op.get_bind()
    for key, value in INSTANCE_VALUES.items():
        conn.execute(
            sa.text("DELETE FROM app_settings WHERE key = :key AND value = :value"),
            {"key": key, "value": value},
        )
    conn.execute(
        sa.text("DELETE FROM app_settings WHERE key = 'invitation_email_body' AND value = :body"),
        {"body": INSTANCE_A_INVITATION_BODY},
    )
    for task, model in OLD_OLLAMA_ROWS:
        conn.execute(
            sa.text(
                "INSERT INTO ai_task_configs (task, base_url, model) "
                "SELECT CAST(:task AS VARCHAR), :base_url, :model "
                "WHERE NOT EXISTS "
                "(SELECT 1 FROM ai_task_configs WHERE task = CAST(:task AS VARCHAR))"
            ),
            {"task": task, "base_url": OLD_OLLAMA_BASE_URL, "model": model},
        )

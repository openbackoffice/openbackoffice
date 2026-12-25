"""Session MK-4: der zweite Kanal, und alle Bestandsabonnenten darauf

Revision ID: d3a75f1c8e42
Revises: b8e4c1a90d37
Create Date: 2026-08-19

WARUM
-----
Der nächste Newsletter soll die Leute Sprache und Kanal wählen lassen. Kanäle
gab es bis hier genau einen je Firma (`default`), also war „Kanal wählen" eine
Auswahl ohne Auswahl. Diese Migration legt den zweiten an und stellt den
Ausgangszustand her, von dem aus gewählt wird.

MK-1, Entscheidung 5, hat diese Trennung vertagt und dabei vorausgesagt, was sie
kosten würde: **der Kanal ist eine ZEILE, keine Spalte.** Die Voraussage hält —
hier steht kein `ALTER TABLE`, nur `INSERT`.

DIE ENTSCHEIDUNG, DIE DIESE MIGRATION AUSFÜHRT
----------------------------------------------
the operator, 2026-08-19, auf die Frage was mit denen geschieht, die nie gefragt
wurden: **beide Kanäle.** Begründung: sie haben „den Newsletter" abonniert, und
der teilt sich jetzt auf — niemand bekommt weniger, als er bestellt hat. Die
verworfene Lesart war „nur familiär, das Magazin muss man aktiv wollen".

Daraus folgt der Backfill unten, und er ist mehr als ein `INSERT`:

  * **Der Status wird GESPIEGELT, nicht auf 'subscribed' gesetzt.** Der Prompt
    sagte „mit `status='subscribed'`", und für die 94 aktiven stimmt das auch.
    Für die vier gesperrten (3 hardbounce, 1 Abmeldung) wäre es falsch und würde
    genau die Drift erzeugen, gegen die `apply_status_to_subscriptions`
    geschrieben ist: die globale Achse sagt „nicht schreiben", die Kanal-Achse
    sagte „abonniert". Gespiegelt wird die Zeile des `default`-Kanals, weil die
    den heutigen Wahrheitsstand trägt.
  * **`ON CONFLICT DO NOTHING`** nach Muster f2c7a48b6e15: ein zweiter Lauf darf
    keine zweite Zeile erzeugen, und `uq_newsletter_subscription` ist die
    Instanz, die das entscheidet — nicht ein `SELECT` davor.
  * **Die Zahl wird zur Laufzeit gelesen.** Am 19.08. waren es 98 Kanten; der
    stündliche Pull legt weitere an, während das hier geschrieben wird. Deshalb
    steht unten kein `WHERE id <= 98` und keine Zahl irgendwo.

DER ANZEIGENAME ÄNDERT SICH, DER SCHLÜSSEL NICHT
------------------------------------------------
`default` bleibt `default`. Der Schlüssel steht in 98 Kanten, in
`services/marketing.py`, im Kampagnen-Router und in jedem Marketing-Test; ein
sprechender Schlüssel wäre schöner und kostet eine Datenmigration plus jede
Fundstelle. Was ein Mensch sieht, ist `channels.name`, und der ändert sich:
„Newsletter" → „Friends & Family". Der alte Name war der Grund, aus dem die
Trennung unsichtbar blieb — „Newsletter" liest sich als Oberbegriff über beide
Kanäle statt als einer von zweien.

⚠️ `WHERE name = 'Newsletter'` ist Absicht: ein von Hand geänderter Name bleibt
stehen. Diese Migration korrigiert einen Vorgabewert, sie überschreibt keine
Entscheidung.

BEIDE FIRMEN
------------
tenant A bekommt den Kanal ebenfalls, obwohl dort null Abonnenten stehen. Ein
Kanal ohne Abonnenten ist harmlos; eine Firma, der später als einziger einer
fehlt, ist ein Sonderfall, den niemand erwartet — und `ensure_channels()` würde
ihn beim ersten Zugriff sowieso anlegen, dann aber unbemerkt und ohne diese
Zeile im Protokoll.
"""
from alembic import op

revision = "d3a75f1c8e42"
down_revision = "b8e4c1a90d37"
branch_labels = None
depends_on = None

DEFAULT_KEY = "default"
MAGAZINE_KEY = "magazine"
MAGAZINE_NAME = "Magazine"
MAGAZINE_DESCRIPTION = (
    "Longer written pieces about the region, the farm and travelling here. "
    "Written to be found by strangers as much as read by friends."
)
DEFAULT_NAME_OLD = "Newsletter"
DEFAULT_NAME_NEW = "Friends & Family"
DEFAULT_DESCRIPTION_NEW = (
    "What is going on with us: the personal newsletter, for friends, family "
    "and people we know."
)


def upgrade() -> None:
    # 1 - Der bestehende Kanal bekommt seinen sprechenden Namen. Nur dort, wo
    #     noch der Vorgabewert steht, s. Docstring.
    op.execute(
        f"""
        UPDATE newsletter_channels
           SET name = '{DEFAULT_NAME_NEW}',
               description = '{DEFAULT_DESCRIPTION_NEW}',
               updated_at = now()
         WHERE key = '{DEFAULT_KEY}' AND name = '{DEFAULT_NAME_OLD}'
        """
    )

    # 2 - Der zweite Kanal, für JEDE Firma.
    op.execute(
        f"""
        INSERT INTO newsletter_channels
               (tenant_id, key, name, description, is_active, created_at, updated_at)
        SELECT id, '{MAGAZINE_KEY}', '{MAGAZINE_NAME}', '{MAGAZINE_DESCRIPTION}',
               true, now(), now()
          FROM tenants
        ON CONFLICT (tenant_id, key) DO NOTHING
        """
    )

    # 3 - Jeder bestehende Abonnent auf den neuen Kanal, mit dem Status seiner
    #     `default`-Zeile, nicht pauschal 'subscribed'.
    #
    #     Der JOIN über `tenant_id` ist das, was die Invariante hält: ein
    #     Abonnent bekommt nur den Kanal SEINER Firma. `newsletter_subscriptions`
    #     trägt selbst kein `tenant_id` (bewusst, s. models/marketing.py), und
    #     bis heute hielt die Invariante rein konstruktiv. Ab dieser Session
    #     prüft `load_channel_for_tenant()` sie, aber diese Migration läuft
    #     davor und muss selbst richtig sein.
    op.execute(
        f"""
        INSERT INTO newsletter_subscriptions
               (subscriber_id, channel_id, status, subscribed_at, unsubscribed_at)
        SELECT s.id,
               m.id,
               COALESCE(d.status, CASE WHEN s.status = 'active'
                                       THEN 'subscribed' ELSE 'unsubscribed' END),
               now(),
               CASE WHEN COALESCE(d.status, CASE WHEN s.status = 'active'
                                                 THEN 'subscribed'
                                                 ELSE 'unsubscribed' END)
                         = 'unsubscribed'
                    THEN COALESCE(d.unsubscribed_at, now()) END
          FROM newsletter_subscribers s
          JOIN newsletter_channels m
            ON m.tenant_id = s.tenant_id AND m.key = '{MAGAZINE_KEY}'
          LEFT JOIN newsletter_channels dc
            ON dc.tenant_id = s.tenant_id AND dc.key = '{DEFAULT_KEY}'
          LEFT JOIN newsletter_subscriptions d
            ON d.subscriber_id = s.id AND d.channel_id = dc.id
        ON CONFLICT ON CONSTRAINT uq_newsletter_subscription DO NOTHING
        """
    )


def downgrade() -> None:
    """Rückweg — und was er NICHT rückgängig macht.

    Die Kanten und den Kanal räumt er weg, den Anzeigenamen setzt er zurück.
    Alles davon ist wiederherstellbar, weil es keine Aussage eines Menschen ist.

    ⚠️ **Was hierdurch NICHT zurückgeht, sind die Antworten der Leute.** Wer auf
    der Wahlseite seine Sprache gewählt hat, steht danach weiter auf
    `language_source = 'manual'` — und das ist richtig so, denn er HAT gewählt.
    Der Preis ist, dass die Information „diese Person wurde gefragt" nach einem
    Rückbau nur noch in dieser Spalte steht und aus dem Code nicht mehr
    herleitbar ist: die Seite, die sie erhoben hat, gibt es dann nicht mehr.

    ⚠️ Und ein zweiter, stiller: eine Kampagne, die auf den Magazin-Kanal zeigt,
    verliert durch `DELETE` ihren `channel_id`-Fremdschlüssel. Der Rückweg lässt
    sie deshalb absichtlich auf den `default`-Kanal zeigen, statt am
    Fremdschlüssel zu scheitern — eine Magazin-Kampagne wird dabei still zu
    einer an alle. Wer zurückbaut, prüft die Entwürfe.
    """
    op.execute(
        f"""
        UPDATE newsletter_campaigns c
           SET channel_id = d.id
          FROM newsletter_channels m, newsletter_channels d
         WHERE c.channel_id = m.id
           AND m.key = '{MAGAZINE_KEY}'
           AND d.tenant_id = m.tenant_id
           AND d.key = '{DEFAULT_KEY}'
        """
    )
    op.execute(
        f"""
        DELETE FROM newsletter_subscriptions
         WHERE channel_id IN (SELECT id FROM newsletter_channels
                               WHERE key = '{MAGAZINE_KEY}')
        """
    )
    op.execute(f"DELETE FROM newsletter_channels WHERE key = '{MAGAZINE_KEY}'")
    op.execute(
        f"""
        UPDATE newsletter_channels
           SET name = '{DEFAULT_NAME_OLD}', updated_at = now()
         WHERE key = '{DEFAULT_KEY}' AND name = '{DEFAULT_NAME_NEW}'
        """
    )

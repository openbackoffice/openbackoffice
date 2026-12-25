"""Der gezeichnete Antrag ist ein Dokument, kein Feld am Antrag (2026-08-19).

the operator hatte zwei unterschriebene Urlaubsanträge in der Hand und keinen Ort
dafür. Gemessen: das Link-Feld existierte an GENAU EINEM Moment — hinter dem
Häkchen „Historic backfill" während ein Antrag angelegt wird — und
`PATCH /leave/requests/{id}` weist alles ab, was nicht mehr `draft` ist. Ein
genehmigter Antrag konnte deshalb nie einen Beleg bekommen.

Diese Datei hält die neue Form fest: EINE Zeile in `employee_documents`, die
weiss, zu welchem Antrag sie gehört — sichtbar im Documents-Tab UND am Antrag,
ohne zweite Kopie.

**Was hier NICHT geprüft werden kann:** die Übernahme der Altbestände. Die
Testdatenbank baut ihr Schema über `SQLModel.metadata.create_all()`, nicht über
Alembic — Migrations-SQL läuft in dieser Suite nie. Die Übernahme wurde darum
von Hand als Rundlauf auf der Dev-Datenbank gemessen (downgrade → Zeile mit
`document_url` anlegen → upgrade → Dokument da, Spalte leer → downgrade → Link
zurück). Das steht hier, damit niemand die grüne Suite für einen Beleg hält, den
sie nicht liefert.
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User


async def _employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Signed",
        "last_name": "Sheets",
        "employment_type": "permanent",
        "hire_date": "2024-01-01",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _types(client: AsyncClient, headers: dict) -> dict:
    r = await client.post("/api/v1/leave/types/seed-defaults", headers=headers)
    assert r.status_code == 200, r.text
    return {t["code"]: t for t in r.json()}


async def _approved_request(client: AsyncClient, headers: dict, emp_id: int, type_id: int,
                            **overrides) -> dict:
    """A request that is past draft — the state in which the operator got stuck."""
    payload = {
        "employee_id": emp_id,
        "leave_type_id": type_id,
        "start_date": "2025-03-03",
        "end_date": "2025-03-04",
        "record_as_approved": True,
        **overrides,
    }
    r = await client.post("/api/v1/leave/requests", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _documents(client: AsyncClient, headers: dict, emp_id: int) -> list[dict]:
    r = await client.get(f"/api/v1/staff/employees/{emp_id}/documents", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# ── Der Beleg lässt sich an einen GENEHMIGTEN Antrag hängen ──────

@pytest.mark.asyncio
async def test_a_signed_sheet_attaches_to_an_approved_request(
    client: AsyncClient, admin_user: User
):
    """Der Kern der Runde: genau das ging vorher nicht."""
    headers = auth_headers(admin_user)
    types = await _types(client, headers)
    emp = await _employee(client, headers, email="signed.approved@identity.example.com")
    req = await _approved_request(client, headers, emp["id"], types["annual"]["id"])
    assert req["status"] == "approved"

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/documents/link",
        headers=headers,
        json={
            "doc_type": "leave_request",
            "external_url": "https://1drv.ms/b/s!fake/signed-annual.pdf",
            "filename": "Signed Annual leave 2025-03-03.pdf",
            "leave_request_id": req["id"],
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["leave_request_id"] == req["id"]

    # …und dieselbe Zeile steht im Documents-Tab. Eine Zeile, zwei Flächen.
    docs = await _documents(client, headers, emp["id"])
    mine = [d for d in docs if d["leave_request_id"] == req["id"]]
    assert len(mine) == 1
    assert mine[0]["doc_type"] == "leave_request"


@pytest.mark.asyncio
async def test_the_request_itself_no_longer_carries_a_document_url(
    client: AsyncClient, admin_user: User
):
    """`document_url` ist bewusst aus der Antwort raus: eine zweite, nicht mehr
    beschreibbare Kopie sichtbar zu lassen wäre genau die Drift, die der Umzug
    beendet. `extra="forbid"` macht ein Vergessen laut statt still."""
    headers = auth_headers(admin_user)
    types = await _types(client, headers)
    emp = await _employee(client, headers, email="signed.nourl@identity.example.com")
    req = await _approved_request(client, headers, emp["id"], types["annual"]["id"])
    assert "document_url" not in req

    # Und der PATCH nimmt ihn auch nicht mehr an.
    draft = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2025-05-05", "end_date": "2025-05-05",
    })
    assert draft.status_code == 201, draft.text
    r = await client.patch(
        f"/api/v1/leave/requests/{draft.json()['id']}",
        headers=headers,
        json={"document_url": "https://example.com/x.pdf"},
    )
    assert r.status_code == 422, r.text


# ── Der Backfill-Weg schreibt jetzt ein Dokument ─────────────────

@pytest.mark.asyncio
async def test_a_historic_backfill_link_becomes_a_document(
    client: AsyncClient, admin_user: User
):
    """Das Feld auf dem WEG HINEIN bleibt — das Formular ist unverändert. Nur wo
    es landet, hat sich geändert."""
    headers = auth_headers(admin_user)
    types = await _types(client, headers)
    emp = await _employee(client, headers, email="signed.backfill@identity.example.com")
    req = await _approved_request(
        client, headers, emp["id"], types["annual"]["id"],
        document_url="  https://1drv.ms/b/s!fake/old-sheet.pdf  ",
    )

    docs = await _documents(client, headers, emp["id"])
    mine = [d for d in docs if d["leave_request_id"] == req["id"]]
    assert len(mine) == 1
    # Getrimmt, und mit einem Namen, der in der Liste etwas aussagt.
    assert mine[0]["external_url"] == "https://1drv.ms/b/s!fake/old-sheet.pdf"
    assert mine[0]["filename"] == "Signed Annual leave 2025-03-03.pdf"
    assert mine[0]["doc_type"] == "leave_request"


@pytest.mark.asyncio
async def test_a_blank_backfill_link_creates_nothing(
    client: AsyncClient, admin_user: User
):
    """Leerzeichen sind kein Dokument — eine Zeile ohne Ziel verletzte ausserdem
    `ck_employee_document_has_source`."""
    headers = auth_headers(admin_user)
    types = await _types(client, headers)
    emp = await _employee(client, headers, email="signed.blank@identity.example.com")
    req = await _approved_request(
        client, headers, emp["id"], types["annual"]["id"], document_url="   ",
    )
    docs = await _documents(client, headers, emp["id"])
    assert [d for d in docs if d["leave_request_id"] == req["id"]] == []


# ── Die Verknüpfung darf nicht über Personen hinweg zeigen ───────

@pytest.mark.asyncio
async def test_a_document_cannot_be_hung_off_someone_elses_request(
    client: AsyncClient, admin_user: User
):
    """Kein Leck — die Akte bleibt Klasse 4 —, aber ein Datensatz, der etwas
    Unwahres über die Abwesenheiten eines Menschen behauptet."""
    headers = auth_headers(admin_user)
    types = await _types(client, headers)
    mine = await _employee(client, headers, email="signed.mine@identity.example.com")
    theirs = await _employee(client, headers, email="signed.theirs@identity.example.com")
    their_req = await _approved_request(client, headers, theirs["id"], types["annual"]["id"])

    r = await client.post(
        f"/api/v1/staff/employees/{mine['id']}/documents/link",
        headers=headers,
        json={
            "doc_type": "leave_request",
            "external_url": "https://1drv.ms/b/s!fake/not-mine.pdf",
            "filename": "not-mine.pdf",
            "leave_request_id": their_req["id"],
        },
    )
    assert r.status_code == 404, r.text

    r = await client.post(
        f"/api/v1/staff/employees/{mine['id']}/documents/link",
        headers=headers,
        json={
            "doc_type": "leave_request",
            "external_url": "https://1drv.ms/b/s!fake/ghost.pdf",
            "filename": "ghost.pdf",
            "leave_request_id": 99_999_999,
        },
    )
    assert r.status_code == 404, r.text


# ── Löschwege, die der neue Fremdschlüssel berührt ───────────────

@pytest.mark.asyncio
async def test_deleting_a_draft_keeps_the_document_and_drops_the_link(
    client: AsyncClient, admin_user: User
):
    """Ein verworfener Entwurf ist kein Grund, abgelegte Papiere zu löschen —
    und der Fremdschlüssel muss trotzdem freigegeben werden."""
    headers = auth_headers(admin_user)
    types = await _types(client, headers)
    emp = await _employee(client, headers, email="signed.draft@identity.example.com")
    draft = (await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2025-07-07", "end_date": "2025-07-07",
    })).json()
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/documents/link",
        headers=headers,
        json={
            "doc_type": "leave_request",
            "external_url": "https://1drv.ms/b/s!fake/draft-sheet.pdf",
            "filename": "draft-sheet.pdf",
            "leave_request_id": draft["id"],
        },
    )
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]

    r = await client.delete(f"/api/v1/leave/requests/{draft['id']}", headers=headers)
    assert r.status_code == 204, r.text

    docs = await _documents(client, headers, emp["id"])
    kept = next(d for d in docs if d["id"] == doc_id)
    assert kept["leave_request_id"] is None


@pytest.mark.asyncio
async def test_hard_deleting_an_employee_still_works_with_a_linked_document(
    client: AsyncClient, admin_user: User
):
    """`employee_documents.leave_request_id` zeigt jetzt auf `leave_requests`,
    also müssen die Dokumente VOR den Anträgen weg. `delete_employee` tat das
    schon in dieser Reihenfolge — ab jetzt hält es ein Test fest, statt sich
    darauf zu verlassen."""
    headers = auth_headers(admin_user)
    types = await _types(client, headers)
    emp = await _employee(client, headers, email="signed.purge@identity.example.com")
    req = await _approved_request(client, headers, emp["id"], types["annual"]["id"])
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/documents/link",
        headers=headers,
        json={
            "doc_type": "leave_request",
            "external_url": "https://1drv.ms/b/s!fake/purge.pdf",
            "filename": "purge.pdf",
            "leave_request_id": req["id"],
        },
    )
    assert r.status_code == 201, r.text

    r = await client.delete(f"/api/v1/staff/employees/{emp['id']}", headers=headers)
    assert r.status_code == 204, r.text
    assert (await client.get(
        f"/api/v1/staff/employees/{emp['id']}", headers=headers
    )).status_code == 404

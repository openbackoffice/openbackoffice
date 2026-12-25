# Contributing to OpenBackoffice

Thanks for your interest in improving OpenBackoffice. Please read this first: the
way a change reaches a release here is a little different from a typical GitHub
repository, and knowing how saves wasted work.

## How this repository is produced

The public repository is a **generated extract**, not a hand-edited repository.
A script builds it from a private working repository against a fixed include
list. Each release arrives as one commit; the working repository's history stays
private.

Two consequences follow:

- **A pull request opened against the public repository cannot be merged into it
  directly** — the next regeneration would overwrite it. A PR is still useful: it
  is read as a proposed patch, and if it is accepted a maintainer applies the
  change in the source, so it reaches everyone in the next generated release,
  with attribution.
- **The authoritative source is the maintainers' repository.** The full history
  lives there. The test suite and the development stack are part of this
  repository, so you can build and test a change before you propose it.

## Reporting a bug or asking for a feature

Open an issue using the templates. A good bug report says what you did, what you
expected and what happened instead, with the module, the steps, and a screenshot
where it helps.

**Security issues are different: do not open a public issue.** Report them
privately with the "Report a vulnerability" button on the repository's Security
tab (GitHub's private vulnerability reporting). A vulnerability disclosed in the
open puts every installation at risk before a fix exists.

## Proposing a change

1. **Open an issue first** for anything beyond a typo, so the approach can be
   agreed before you spend time on it. This suite is deliberately small and
   opinionated; not every change fits every installation.
2. **Keep it focused.** One change per pull request. A PR that fixes a bug and
   reformats a file is two reviews pretending to be one.
3. **Match the house rules.** Code and all user-facing text are in English. The
   backend is Python (type hints, Pydantic v2, SQLModel, Alembic for every schema
   change); the frontend is TypeScript (strict), React and Tailwind. No
   installation-specific data — names, addresses, network details or secrets —
   in code, fixtures or documentation.
4. **Sign off your commits** (`git commit -s`). That certifies you wrote the
   change and may submit it under this project's licence — the Developer
   Certificate of Origin, <https://developercertificate.org>. By contributing you
   agree your work is licensed under AGPL-3.0.

## Licence

This project is licensed under the GNU Affero General Public License v3
(AGPL-3.0-only); see [LICENSE](LICENSE), and [NOTICE](NOTICE) for the third-party
components. Contributions are accepted under the same licence. Because the suite
links an AGPL-3.0 component for PDF handling, the whole work is and stays AGPL: a
contribution may not add a dependency whose licence is incompatible with AGPL-3.0
(the dependency licence audit is kept with the source).

## Review and merge

- **Only the maintainers merge.** An accepted change is applied in the source by
  a maintainer, and the public repository is regenerated from there.
- **What is checked before a change ships**, every time:
  - the backend test suite passes (`pytest`) and the frontend type-checks and
    tests pass (`tsc --noEmit`, `vitest`);
  - the **neutrality gate** is clean — no installation's identity (names,
    addresses, network details) and no secret anywhere in the shipped tree;
  - any new dependency is licence-compatible with AGPL-3.0;
  - the change keeps the **rights model** intact — every route checks its module
    and its company on the server, never only in the UI — and respects the
    standing rules (strict schemas, English UI strings, no raw SQL, the
    mail-safety rules).

## Running it locally

To **run** a release, use the installer: `docs/operator-guide.md` in the public
repository ([INSTALL.md](services/erp/app/INSTALL.md) is the way by hand). To **develop**, you need
git and Docker with the compose plugin. Run everything below in the directory that
holds `docker-compose.yml` (`services/erp/app/` in the public repository), on a
machine that does not already run an installation: the stack uses fixed container
names and the ports 5432, 8000 and 5173. On Windows, use Git Bash or WSL for these
commands.

```bash
cp .env.example .env          # then set SECRET_KEY in it (openssl rand -hex 32)
docker compose up -d --build  # postgres, backend, frontend
docker compose exec backend alembic upgrade head
```

Open <http://localhost:5173/setup> to create the first user and company. The
first build downloads the speaker separation models and takes a few minutes.
Outgoing mail is off and no AI key is set until you change that in `.env`.

The checks a change has to pass:

```bash
docker compose exec backend pytest                 # all backend tests
docker compose exec backend pytest -k crm            # only the tests with "crm" in their name
docker compose exec backend pytest -p no:cacheprovider /ai/tests   # the model catalog
docker compose exec frontend npx tsc --noEmit
docker compose exec frontend npx vitest run
```

The backend tests use their own database, `brightfuture_test`, which is created
on the first start. They need no key and no account. Some tests skip themselves
when a tool or file they read is missing; the reason is in `pytest -rs`. A few
tests that only check the maintainers' own host scripts are not shipped.

`make up`, `make migrate`, `make test-backend` and `make test-frontend` are
shortcuts for the same commands. Every compose command reads `.env`, `make down`
included, so keep the file until you have stopped the stack.

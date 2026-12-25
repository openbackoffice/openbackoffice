# services/erp

**Purpose.** Run the ERP stack for one instance. This folder stays thin and is data only;
`lib/erp.sh` follows it.

| File | Holds |
|---|---|
| `service.conf` | the version (`ERP_TAG`), where the ERP comes from (`ERP_SOURCE`), ports, the setup questions, what is "not yet" |
| `secrets.def` | secret names and classes (`generated` / `ui-only`), never values |
| `env.map` | the ERP's `.env` as a table: neutral name → ERP name → value. The `.env` is written from this table and from nothing else |
| `compose.override.yml` | ERP settings a new instance must not inherit, each with its reason. Empty today |
| `app/` | the ERP itself, when `ERP_SOURCE="tree"` |

**`./install.sh new` — what it does, in order.**
1. Pre-flight (`lib/checks.sh`). Without root, checks that cannot read their source say
   "NOT measured" and print the command for the operator; they never guess.
2. Ask the machine-level questions of `service.conf` (or read them from `--answers FILE`).
   What is not built yet is reported as "not yet"; nothing pretends to configure it.
3. Target directory: absent or empty → create it with a marker; ours → second run;
   anything else → refuse.
4. The ERP into `<target>/erp`: with `ERP_SOURCE="tree"` copied from `app/` of this
   checkout; with `"clone"` cloned at the tag `ERP_TAG` from the repository the operator
   names (checked **as a tag** before anything is written; a branch of the same name does
   not count), then HEAD verified against the tag.
5. Read the ERP's environment prefix from its compose file (`<P>` in `env.map`) and check
   that the compose file reads every name in `env.map`, and that `env.map` sets every name
   the compose file requires.
6. Secrets: `generated` ones are created once, as hex. **A second run keeps them**: an
   existing `.env` without its `SECRET_KEY` stops the run, and so does a database volume
   without its `.env` (a new data key would make every stored credential unreadable).
7. Write `.env` (mode 600, through a file in memory, umask restored), the bind-mount
   sources as the instance's user, and `instance.yml`.
8. `--prepare-only` stops here. Otherwise: port check, then
   `docker compose --project-directory <target>/erp -f <target>/erp/docker-compose.prod.yml -f compose.override.yml --env-file <target>/.env -p <instance> up -d --build`.
9. Wait for `/health`, then verify effects from the running stack: migrations at head,
   `ARMING_ENFORCE=true` in the backend, `GET /api/v1/setup` → `needed: true`.
10. Print the `/setup` address. The first admin, companies and modules are entered there.
    Every channel stays **unarmed**; arming is the operator's step, in the ERP's settings.

**Migrations run in exactly one place:** the backend's start command in the ERP's compose
file (`alembic upgrade head && exec uvicorn …`). The installer runs no second migration.

**Open.**
- The ERP's compose file publishes 9443 and 5433 fixed: one ERP per machine. The installer
  checks both ports before the first start and refuses on a clash. A port override comes
  when a machine needs two instances.
- The ERP's environment names carry its project prefix. `env.map` writes `<P>`, and the
  installer reads the prefix from the compose file; a renamed prefix changes nothing here,
  unless the prefix disappears altogether.

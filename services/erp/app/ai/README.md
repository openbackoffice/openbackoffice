# ai/ — model catalog and hardware profile

Every instance runs on different hardware, from a small CPU-only box to a
machine with a large GPU. This directory lets the AI layer take what the
hardware can do and stay reliable there, without any model id written into
the code that calls models.

Standard library only (Python 3.9+). Nothing here knows which installation it
runs on: no host names, no addresses, no user names, no company names.

## Files

| File | Role |
|---|---|
| `models.catalog.json` | The **only** place a model id is written down: models, providers, tiers, and the lanes that map a job to a model. |
| `ai_catalog.py` | Reader: catalog, profile, hardware fingerprint, tier proposal, lane resolution, audit. Also a CLI. |
| `ai-hwprobe.py` | Measures the machine and benchmarks every installed local model; writes the profile. |
| `tests/test_ai_catalog.py` | Portable tests for the three files above. |
| `tests/test_repo_wiring.py` | Tests for **this** repository's callers. Does not move with the directory. |

## Lanes, not model ids

Callers ask for a job, and get an id:

```python
import ai_catalog
ai_catalog.lane("chat.cloud.default")   # -> a cloud model id
ai_catalog.lane("chat.local")           # -> the local chat model for this machine's tier
```

Cloud lanes are the same everywhere. Local lanes (`*.local`) have one model
per tier, and the tier comes from the measured profile. A local lane without
a profile raises `ProfileMissing`; it never guesses.

Ids are the provider's own, checked against its **live** model list. A short
alias that works today can disappear: two did on 2026-09-26, while the
vendor-prefixed ids of the same models stayed. Check the live list before you
edit an id.

## Placement: where a local model runs

Every local model says where it has to run: `gpu`, `cpu` or `any`. A `cpu`
model must never touch the accelerator; the typical case is an embedding model
next to a chat model that fills the GPU. Some callers cannot ask for the CPU
(an OpenAI-style `/v1/embeddings` has no such option), so a `cpu` model is a
model **tag** pinned to the CPU by its Modelfile (`num_gpu 0`), listed with a
`build` entry: `from` the registry model and the `modelfile` to build it with.
Same weights, interchangeable vectors.

- The probe measures a `cpu` model with the accelerator off, as it runs.
- The audit reports a `cpu` model that holds accelerator memory (`/api/ps`),
  and, given `--erp-embedding <model>`, an application embedding with a model
  other than the tier's `embed.local`.
- A missing host-built model gets the build as its hint, not an `ollama pull`.

## Decision lanes (`decide.*`)

A lane named `decide.<name>.<local|cloud>` returns a machine-readable verdict
instead of prose: `yesno`, `category` or `score`, declared per lane in
`decide.lanes`. The validator refuses a decide lane that does not say which.

**A decision lane is a layer, never a security boundary.** A model that reads
attacker text can be steered by it, decision models included. What an action
is allowed to do is decided by code, permissions and approval queues; a
verdict can only add friction. The catalog ships the type with no lanes.

## Cloud keys

`cloud_key(provider)` returns a cloud provider's key from ONE file,
`$AI_KEY_DIR/<key_file>` (default `$AI_STATE_DIR/keys/`), one `KEY=value`
line, or `""`. `""` means: make no cloud call, and do not look for the key
anywhere else. The application that owns the key writes the file only while
the machine is cleared for cloud calls and removes it otherwise, so a restored
copy on new hardware is local-only for every caller. The format doubles as a
systemd `EnvironmentFile=`.

## Tiers

| Tier | Usable accelerator memory | Local chat |
|---|---|---|
| S | none, or under 8 GB | 3–4B |
| M | 8–24 GB, including shared memory on an integrated GPU | 7–14B |
| L | 24 GB or more | largest measured |

Memory decides first, then **measured** speed: if the tier's chat model
generates slower than `min_gen_tokens_per_s.interactive` on this machine, the
probe proposes the tier below. On an integrated GPU the small fixed VRAM
carve-out is not the limit; the shared (GTT) memory is.

## The profile

`ai-hwprobe.py` writes `$AI_PROFILE` (default `~/.local/state/ai/profile.json`):
hardware, a fingerprint of it, the local model server's installed models,
benchmarks per model (prompt and generation tokens/s, embedding throughput),
and the tier.

- **Side effects:** benchmarking loads models. Every model that was not loaded
  before is unloaded right after its run; every model that was loaded before
  and got pushed out is loaded again at the end.
- **A changed tier is proposed, not applied.** The profile keeps the current
  tier until you rerun with `--accept`. Changing it changes which local models
  answer.
- **No local model server** is a result ("no local model"), not a crash.
- **Do not back the profile up.** It describes the machine. After a restore
  onto new hardware, run the probe again; the audit reports a profile whose
  fingerprint does not match the machine.

```bash
python3 ai-hwprobe.py              # measure + benchmark, write the profile
python3 ai-hwprobe.py --no-bench   # hardware only
python3 ai-hwprobe.py --accept     # take a proposed tier change
python3 ai_catalog.py audit        # OK/BAD/SKIP lines, exit code = number of BAD
python3 ai_catalog.py audit --erp-embedding bge-m3-cpu   # also check an app's embedding model
```

## Environment

| Variable | Default |
|---|---|
| `AI_CATALOG` | `models.catalog.json` next to `ai_catalog.py` |
| `AI_STATE_DIR` | `$XDG_STATE_HOME/ai`, else `~/.local/state/ai` |
| `AI_PROFILE` | `$AI_STATE_DIR/profile.json` |
| `AI_OLLAMA_URL` | from the catalog (`http://localhost:11434`) |
| `AI_KEY_DIR` | `$AI_STATE_DIR/keys` |

## Tests

```bash
python -m pytest ai/tests -q
```

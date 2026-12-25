# services/ai

**Purpose.** Lets the ERP of an instance reach a model server on the same machine, so the
messenger assistant can answer free questions with a local model first. The ERP makes every
model call itself, through its one AI client (limit, cost log, arming); this folder only
opens the path from the instance's containers to the model server.

| File | What it is |
|---|---|
| `ai-proxy-install.sh` | root, once per machine: installs the forwarder, prints its end state |
| `sovereign-ai-proxy.socket` | listens on the address of Docker's default bridge (from a drop-in the script writes) |
| `sovereign-ai-proxy.service` | forwards each connection to the model server on loopback |

The model server itself (Ollama) is the operator's to install, and so are the models: they
are large, and the disk is the operator's. The ERP asks for these, by the machine's measured
tier (on a machine nobody measured, the smallest tier):

| Stage | Small machine (no accelerator) | Larger machine |
|---|---|---|
| planning, condensing | `qwen3:4b` | `gemma3:12b` |
| answer | `gemma3:4b` | `gemma3:12b` |

Steps for an operator: `docs/operator-guide.md`, section 14 (the messenger bot).

**Check:** `./install.sh ai status DIR` as the instance's user: read-only, no root, exit code
= number of findings. It asks systemd whether the forwarder is enabled and active, then runs
a probe inside the instance's backend: the address it calls, whether the model server
answers there, and whether each model the stages ask for is installed.

Rules:

- the model server keeps listening on loopback; nothing on the site network can reach it;
- the forwarder is enabled, so it is there after a restart;
- no model is pulled by this folder; a missing one is a finding with the command to fetch it.

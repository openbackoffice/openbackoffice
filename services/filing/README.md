# services/filing

**Purpose.** Documents from the ERP (sent invoices, paid supplier invoices, expenses with
their receipts, the yearly expense sheet) into each company's accounting folder: a cloud
drive, a server, or a disk of this machine. Setup for an operator:
`docs/operator-guide.md`, section 15; how it is built: `docs/ARCHITECTURE.md`, "Filing".

```
./install.sh filing init   <instance dir> [--answers FILE]   connect the storage, prove each folder
./install.sh filing run    <instance dir>                    what the timer calls
./install.sh filing status <instance dir>                    read-only; exit code = number of findings
sudo services/filing/timer-install.sh <instance dir> [--remove]
```

| File | What it is |
|---|---|
| `filing.conf` | where the ERP's script is, unit name, limits |
| `sovereign-filing@.service`, `sovereign-filing@.timer` | one run every minute, as the instance's user |
| `timer-install.sh` | installs both, prints the measured end state |

**Rules.** Folders are named in the ERP, one per company, and nowhere else; this machine
keeps the list of the ones it connected and refuses the rest. The list belongs to one
machine. A folder that does not exist is never made, and a local one whose disk is not
mounted files nothing. A document that cannot be filed waits or fails visibly in the ERP;
it is never lost. A run by hand proves the function, never the operation: operation is a
timer that is installed, enabled and has run by itself.

The only answer `init` takes from an answer file is `FILING_TARGET`, the type of a storage
this machine does not know yet (`backup/targets/targets.def`).

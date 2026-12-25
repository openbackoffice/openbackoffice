# services/dyndns

**Purpose.** A public name that follows a line whose public address changes: the machine
tells the DNS host its address every 5 minutes. Needed only with a public certificate on
such a line; optional. Setup for an operator: `docs/operator-guide.md`, section 9.

```
./install.sh dyndns init   <instance dir> [--answers FILE] [--replace]   store the update address, prove it
./install.sh dyndns run    <instance dir>                                what the timer calls
./install.sh dyndns status <instance dir>                                read-only; exit code = number of findings
sudo services/dyndns/timer-install.sh <instance dir> [--remove]
```

| File | What it is |
|---|---|
| `dyndns.conf` | unit name, limits |
| `sovereign-dyndns@.service`, `sovereign-dyndns@.timer` | one run every 5 minutes, as the instance's user |
| `timer-install.sh` | installs both, prints the measured end state |

**What the DNS host has to offer.** A secret `https` address that enters the caller's
address when it is called and answers `ipv4: <address>` in plain text. cPanel's *Dynamic
DNS* does; another host may answer differently, and then a run fails instead of guessing.

**Rules.** The update address is a secret: whoever has it can point the name anywhere. It
is typed hidden or read from stdin, kept in `<instance dir>/dyndns.url` (mode 600), and
appears in no message and on no command line. IPv4 only, because that is what the router
forwards. The setup belongs to one machine: a copy restored elsewhere reports nothing. A
run by hand proves the function, never the operation: operation is a timer that is
installed, enabled and has run by itself.

The only answer `init` takes from an answer file is `DYNDNS_HOST`, the public name; the
update address then comes on stdin.

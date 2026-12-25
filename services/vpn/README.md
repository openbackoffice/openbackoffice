# services/vpn

**Purpose.** Operator access without opening ports. Two meshes side by side:
**Tailscale** is the base and the way back; **Nostr VPN** is the account-free one,
optional. Neither makes an instance public.

## Tailscale

- Installed and signed in by the operator (`docs/operator-guide.md`, section 4). No auth
  key is stored on the machine; the login happens in a browser.
- A machine joins as a plain node. Only a machine that should route a whole network
  advertises subnet routes, and their approval in the admin console is a human step:
  advertised and unapproved looks done from the machine and fails from outside.
  `lib/net.sh: vpn_up_command` prints the command for either role.

## Nostr VPN (account-free)

Devices find each other through signed Nostr events and talk over FIPS (the project's own
data plane, not WireGuard). No account, no coordination server. One device of the
operator is the **admin**: it approves every join request by hand. Pinned in `nvpn.conf`
(version, archive sha256, ports); read before it ran: the archive's `install.sh` (four
lines, copies the binary), the two units `nvpn service install` writes, the egress guard
(applies nothing without an exit).

Order, with the role that does each step:

1. **Admin device (operator):** install the Nostr VPN app, create a network. On Windows the
   per-user app cannot create its network adapter on its own ("access denied"): in its
   Settings, *Install service*, confirm the system prompt, then switch it on.
2. **Machine (root):** `sudo services/vpn/nvpn-install.sh --join`. It records network and
   DNS state, installs the pinned binary, creates the identity (once), sets node name and
   the inbound ports (SSH, the ERP's proxy), installs and enables both units, prints the
   difference to before, then shows a `nvpn://join-request/…` link and waits. **The link
   holds a secret:** it goes into the admin app only (*Link Device*), never into a chat or
   a repository. Check that the app shows the device id the script printed, then approve.
3. **Machine (instance user):** the mesh address is final only after the approval (before,
   it is a placeholder). Add `ERP_MESH_HOST=<address>` to the instance's answer file and
   run `./install.sh new --answers FILE` again: the proxy then answers on the mesh address
   too, as a second site next to `localhost`. Only the proxy container is recreated.
4. **Check:** `./install.sh vpn status <instance dir>` — read-only, no root, exit code =
   findings.
5. **Each further device:** install the app (same version), make a join request there,
   bring its link to the admin device on a channel only the operator uses, approve. A phone
   can usually run one VPN at a time: switching Nostr VPN on switches Tailscale off there,
   and back.

**Not used, on purpose:** exit nodes, the paid-exit marketplace (Bitcoin/Cashu), WireGuard
exits, the mesh's DNS management. `vpn status` turns red if a default route goes over the
mesh, if `resolv.conf` points at it, or if anything but a loopback resolver listens on port
53.

**Known limits:** the `<name>.nvpn` names did not resolve on a Windows PC, so access is by
address; a browser sends no server name for an address and gets the certificate of the
site host name, so the warning names a mismatch on top of the untrusted internal CA. The
path through the mesh was measured several times slower than Tailscale. "Every device on
one version" is discipline: the apps update themselves, and `vpn status` checks the
machine's binary only.

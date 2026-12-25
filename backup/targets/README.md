# Backup targets

`targets.def` is the list `install.sh backup init` offers: one row per type, each optional,
any target the operator chooses. Every type goes through rclone. `tested = yes` only where
a backup to that type was written AND restored from it: today `none` (local only) and
`drive`. Every other type is offered with the probe as its only proof, and the installer
says so.

Cloud drives with a browser consent (`consent` column) are set up by `backup init` itself.
For the others it names the step and checks the result.

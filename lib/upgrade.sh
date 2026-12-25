# shellcheck shell=bash
# `install.sh upgrade DIR [--prepare-only]` — move one instance's ERP to the
# tag this checkout pins (services/erp/service.conf), F32.
#
# Until this mode, `new` refused a clone at another tag ("changing the ERP
# version is an upgrade, not this mode") and nothing else existed: instance B
# was moved to v1.3.0 by hand on 2026-11-17. The order, and why:
#
#   1. read the instance (erp_open), refuse a clone with local changes, check
#      the tag exists upstream (E14)            — nothing written yet
#   2. labelled backup `pre-<tag>`               — stop if there is none
#   3. fetch the tag into the clone, check it out — stop if that fails
#   4. the checks `new` runs on the pinned compose file: prefix, env.map in
#      both directions, secrets kept, .env, bind sources, instance.yml
#      — on failure the clone goes back to the commit it was at, and the .env
#        is only written after every check passed
#   5. rebuild and start, then health and the migration head (the backend
#      migrates on start), and the first run must already be done
#
# The backup comes first because step 5 migrates the database and a migration
# is not undone by checking out the old tag again: the way back is
# `install.sh restore --from <backup dir> --snapshot <id>`. An off-site copy
# that failed does not stop the upgrade (the local snapshot is there, and the
# backup itself says so); no snapshot at all does.
#
# Sourced by install.sh after erp.sh and backup.sh. Needs $ROOT.

# The ERP is already at the pinned version, but the bot's code in this checkout
# may be newer than the copy the instance runs: it is not part of the ERP's
# version, so the step above would never bring it. Found on instance B after a
# bot-only change: `upgrade` said "nothing to upgrade" and `bot status` reported
# other code (F64). No backup: nothing the database holds changes.
_upgrade_bot_only() {
  local prepare="$1" have
  have="$(grep -m1 '^BOT_CODE_HASH=' "$E_ENV" 2>/dev/null | cut -d= -f2-)" || have=""
  [ "$have" != "$(bot_code_hash)" ] || return 0
  log "the bot's code changed in this checkout: refreshing it (no database change, no backup needed)"
  { erp_prefix && erp_secrets && erp_render_env && erp_write_env && erp_dirs; } || return 1
  if [ "$prepare" = prepare-only ]; then log "prepared, bot not restarted (--prepare-only)"; return 0; fi
  erp_compose up -d bot || { fail "recreating the bot container failed"; return 1; }
  log "bot container recreated with this checkout's code"
}

upgrade_main() {
  local dir="" prepare="" from from_tag label
  while [ $# -gt 0 ]; do
    case "$1" in
      --prepare-only) prepare="prepare-only"; shift ;;
      -*)             fail "unknown option $1"; return 64 ;;
      *)              [ -z "$dir" ] || { fail "one instance directory only"; return 64; }; dir="$1"; shift ;;
    esac
  done
  [ -n "$dir" ] || { fail "upgrade DIR [--prepare-only]"; return 64; }
  erp_conf || return 1
  erp_tools git || return 1
  erp_open "$dir" || return 1
  if [ "${SOVEREIGN_SKIP_PREFLIGHT:-}" = 1 ]; then warn "instance user check SKIPPED (SOVEREIGN_SKIP_PREFLIGHT=1)"
  else check_instance_user "$E_TARGET" || return 1; fi
  if [ "$ERP_SOURCE" = tree ]; then _upgrade_tree "$prepare"; return; fi

  [ -d "$E_CLONE/.git" ] || { fail "$E_CLONE is not a git clone; set the instance up with new first"; return 1; }
  [ -z "$(git -C "$E_CLONE" status --porcelain --untracked-files=no)" ] \
    || { fail "$E_CLONE has local changes to tracked files; an upgrade would carry them along or lose them"; return 1; }
  from="$(git -C "$E_CLONE" rev-parse HEAD)"
  from_tag="$(git -C "$E_CLONE" tag --points-at HEAD | head -n1)"
  if git -C "$E_CLONE" tag --points-at HEAD | grep -qxF "$ERP_TAG"; then
    log "erp clone already at $ERP_TAG; nothing to upgrade (a second run of new checks the rest)"
    _upgrade_bot_only "$prepare" || return 1
    return 0
  fi
  # shellcheck disable=SC2034  # read by erp_tag_check (lib/erp.sh)
  E_URL="$(git -C "$E_CLONE" remote get-url origin)" || { fail "$E_CLONE has no origin to fetch from"; return 1; }
  log "upgrade $E_NAME: ${from_tag:-$(git -C "$E_CLONE" rev-parse --short HEAD)} -> $ERP_TAG"
  erp_tag_check || return 1

  # 2. The backup.
  _upgrade_backup || return 1
  label="$U_LABEL"

  # 3. The tag into the shallow clone `new` made, then onto it.
  git -C "$E_CLONE" fetch --quiet --depth 1 origin "refs/tags/$ERP_TAG:refs/tags/$ERP_TAG" \
    || { fail "fetching $ERP_TAG into $E_CLONE failed; the instance is unchanged"; return 1; }
  git -C "$E_CLONE" -c advice.detachedHead=false checkout --quiet "refs/tags/$ERP_TAG" \
    || { fail "checking out $ERP_TAG failed"; _upgrade_back "$from"; return 1; }
  git -C "$E_CLONE" tag --points-at HEAD | grep -qxF "$ERP_TAG" \
    || { fail "clone is not at $ERP_TAG after the checkout"; _upgrade_back "$from"; return 1; }
  log "erp clone at $ERP_TAG ($(git -C "$E_CLONE" rev-parse --short HEAD))"

  # 4. What new checks, against the new compose file; nothing written before all passed.
  [ -f "$E_CLONE/$ERP_COMPOSE_FILE" ] || { fail "$ERP_COMPOSE_FILE missing in the ERP at $ERP_TAG"; _upgrade_back "$from"; return 1; }
  if ! { erp_prefix && erp_volume_guard && erp_secrets && erp_render_env; }; then
    fail "the ERP at $ERP_TAG does not fit this installer; nothing written"; _upgrade_back "$from"; return 1
  fi
  erp_write_env || { _upgrade_back "$from"; return 1; }
  erp_dirs || return 1
  erp_instance_yml || return 1
  if [ "$prepare" = prepare-only ]; then
    log "prepared at $ERP_TAG, not started (--prepare-only); the running stack is still the old one"
    return 0
  fi

  # 5. Rebuild, start, and the effect.
  erp_tools docker curl || return 1
  log "rebuilding and starting $E_NAME at $ERP_TAG (minutes)"
  erp_compose up -d --build || { fail "compose up failed at $ERP_TAG; way back: install.sh restore, snapshot labelled '$label'"; return 1; }
  erp_wait_health || { human "way back: install.sh restore --from <backup dir> --snapshot <the '$label' snapshot>"; return 1; }
  erp_verify upgraded || return 1
  bot_next_steps
  log "done: $E_NAME runs $ERP_TAG; the '$label' snapshot stays until removed by hand"
}

# The labelled backup before any upgrade, into U_LABEL. The label is the tag in
# the label's alphabet (v1.4.0 -> pre-v1-4-0).
_upgrade_backup() {
  local rc=0
  U_LABEL="pre-$(printf '%s' "$ERP_TAG" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9\n' '-')"
  U_LABEL="${U_LABEL:0:40}"
  if [ ! -f "$E_TARGET/backup.conf" ]; then
    fail "$E_NAME has no backup set up; an upgrade migrates the database and needs one first"
    human "./install.sh backup init $E_TARGET, then upgrade again"
    return 1
  fi
  log "backup before the upgrade, labelled '$U_LABEL'"
  backup_now "$E_TARGET" --label "$U_LABEL" || rc=$?
  case "$rc" in
    0) ;;
    3) warn "the snapshot is local only (the off-site copy failed, see above); the upgrade goes on, the way back exists on this machine" ;;
    *) fail "no backup, so no upgrade (backup now exit $rc)"; return 1 ;;
  esac
}

# Tree mode (the extract, E88): `git pull` in the checkout brought a new ERP
# tree and a new ERP_TAG. The new copy is made NEXT to the old one and checked
# there; only then are the two swapped, and the instance's data directory (the
# one bind source inside the copy) moves along. The old copy stays as erp.prev
# until the new stack is healthy.
_upgrade_tree() {
  local prepare="$1" from next="$E_TARGET/erp.next" prev="$E_TARGET/erp.prev" real="$E_CLONE"
  from="$(erp_tree_version "$E_CLONE")"
  [ -n "$from" ] || { fail "$E_CLONE was not copied from an extract checkout (no $ERP_TREE_MARK); this checkout cannot upgrade it"; return 1; }
  if [ "$from" = "$ERP_TAG" ]; then
    log "erp copy already at $ERP_TAG; nothing to upgrade (a second run of new checks the rest)"
    _upgrade_bot_only "$prepare" || return 1
    return 0
  fi
  log "upgrade $E_NAME: $from -> $ERP_TAG (from this checkout's $ERP_TREE)"
  erp_tag_check || return 1
  if [ -e "$next" ] || [ -e "$prev" ]; then
    fail "$next or $prev is left from an earlier upgrade; look at it, then remove it"; return 1
  fi
  _upgrade_backup || return 1

  # 3. The new copy next to the old one. The tree carries no data directory:
  #    one there would be mixed with the instance's.
  erp_copy_tree "$next" || { rm -rf "$next"; return 1; }
  [ ! -e "$next/data" ] || { rm -rf "$next"; fail "the new ERP tree carries a data directory; refusing to mix it with the instance's"; return 1; }

  # 4. What new checks, against the NEW compose file; nothing written before all passed.
  E_CLONE="$next"
  if ! { erp_prefix && erp_volume_guard && erp_secrets && erp_render_env; }; then
    E_CLONE="$real"; rm -rf "$next"
    fail "the ERP at $ERP_TAG does not fit this installer; nothing written"; return 1
  fi
  E_CLONE="$real"

  # The swap. The running stack keeps its mounts (a moved directory keeps its inode).
  mv "$E_CLONE" "$prev" || { rm -rf "$next"; fail "could not move $E_CLONE aside; nothing changed"; return 1; }
  if ! { mv "$next" "$E_CLONE" && { [ ! -e "$prev/data" ] || mv "$prev/data" "$E_CLONE/data"; }; }; then
    _upgrade_tree_back "$prev"; return 1
  fi
  erp_write_env || { _upgrade_tree_back "$prev"; return 1; }
  log "erp copy at $ERP_TAG, the instance's data moved along; the old copy is $prev until the new start is healthy"
  erp_dirs || return 1
  erp_instance_yml || return 1
  if [ "$prepare" = prepare-only ]; then
    log "prepared at $ERP_TAG, not started (--prepare-only); the running stack is still the old one, $prev stays"
    return 0
  fi

  # 5. Rebuild, start, and the effect.
  erp_tools docker curl || return 1
  log "rebuilding and starting $E_NAME at $ERP_TAG (minutes)"
  erp_compose up -d --build || { fail "compose up failed at $ERP_TAG; the old copy is $prev, the '$U_LABEL' snapshot holds the database"; return 1; }
  erp_wait_health || { human "the old copy is $prev, the '$U_LABEL' snapshot holds the database as it was"; return 1; }
  erp_verify upgraded || return 1
  rm -rf "$prev" 2>/dev/null || warn "could not remove $prev completely; remove it by hand"
  bot_next_steps
  log "done: $E_NAME runs $ERP_TAG; the '$U_LABEL' snapshot stays until removed by hand"
}

# The swap undone: the instance's data back into the old copy, the old copy back
# in place. Nothing had started yet, so this is the whole way back.
_upgrade_tree_back() {
  local prev="$1"
  [ ! -e "$E_CLONE/data" ] || mv "$E_CLONE/data" "$prev/data" || true
  if [ -d "$prev" ] && rm -rf "$E_CLONE" && mv "$prev" "$E_CLONE"; then
    fail "upgrade undone: $E_CLONE is the old copy again; the running stack is unchanged"
  else
    fail "could not put the old copy back from $prev"
    human "look at $E_CLONE and $prev by hand; the instance's data directory is in one of them"
  fi
}

# The clone back to where it was, when a step before the start failed. The
# running stack was never touched, so this is the whole way back.
_upgrade_back() {
  if git -C "$E_CLONE" -c advice.detachedHead=false checkout --quiet "$1"; then
    log "erp clone back at $(git -C "$E_CLONE" rev-parse --short HEAD); the running stack is unchanged"
  else
    fail "could not put $E_CLONE back at $1"
    human "git -C $E_CLONE checkout $1"
  fi
}

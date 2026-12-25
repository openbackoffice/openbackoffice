# shellcheck shell=bash
# `install.sh remove DIR` — retire one instance (F2/F3, FIX-1). Before this,
# retiring was a list of hand steps (INST-B-1 removed the test instance so).
#
# Two parts, because the instance's user has no root (E8):
#   1. root:  sudo services/backup/timer-install.sh DIR --remove
#             timer off, its drop-ins, its stamp; the templates when unused
#             (and services/filing/timer-install.sh DIR --remove, when filing is set up; the same for services/dyndns/)
#   2. user:  ./install.sh remove DIR [--confirm NAME] [--with-local-backups]
#             refused while part 1 is not done (no backup run may start into a
#             directory that is being removed); then the stack with its
#             volumes (compose -p NAME down -v), the instance directory, and
#             files the containers wrote as root handed back to the user
#             through a container first, because the host user cannot delete
#             them (BACKUP-1, INST-B-1).
# NOT removed, only named: the off-site copies (they may be the only ones left
# of an instance retired by mistake) and, without --with-local-backups, the
# local backup directory. Confirmed by typing the instance name, or by
# --confirm NAME without a terminal. Nothing here touches another compose
# project: every docker call names this instance's project.
#
# Sourced by install.sh after erp.sh and backup.sh. Needs $ROOT.

remove_main() {
  local dir="" confirm="" withlocal="" v a img left bdir="" bremote="" timer svc part=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --confirm)            confirm="${2:-}"; shift 2 ;;
      --with-local-backups) withlocal=1; shift ;;
      -*)                   fail "unknown option $1"; return 64 ;;
      *)                    [ -z "$dir" ] || { fail "one instance directory only"; return 64; }; dir="$1"; shift ;;
    esac
  done
  erp_conf || return 1; backup_conf; filing_conf; dyndns_conf
  erp_open "$dir" || return 1
  [ "$(id -u)" -ne 0 ] || { fail "remove runs as the instance's user, never as root (root's part: the timer install script)"; return 1; }
  v="$(stat -c %U "$E_TARGET")"
  [ "$v" = "$(id -un)" ] || { fail "$E_TARGET belongs to $v: run remove as that user"; return 1; }
  case "$E_TARGET" in /|/home|/root|"${HOME%/}") fail "refusing to remove $E_TARGET"; return 1 ;; esac
  if [ -f "$E_TARGET/backup.conf" ]; then
    backup_conf_read "$E_TARGET/backup.conf" && backup_conf_check || return 1
    bdir="$B_DIR"; [ "$B_TARGET" = none ] || bremote="$B_REMOTE"
  fi

  # 1. root's part first
  timer="$BACKUP_UNIT@$E_NAME.timer"; svc="$BACKUP_UNIT@$E_NAME.service"
  v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
  a="$(systemctl is-active "$timer" 2>/dev/null)" || true
  if [ "$v" = enabled ] || [ "$a" = active ] || [ -d "$UNIT_DIR/$timer.d" ] || [ -d "$UNIT_DIR/$svc.d" ]; then
    fail "the backup timer of $E_NAME is still installed: root's part comes first, nothing removed"
    human "sudo $ROOT/services/backup/timer-install.sh $E_TARGET --remove"
    part=1
  fi
  timer="$FILING_UNIT@$E_NAME.timer"; svc="$FILING_UNIT@$E_NAME.service"
  v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
  if [ "$v" = enabled ] || [ -d "$UNIT_DIR/$svc.d" ]; then
    fail "the filing timer of $E_NAME is still installed: root's part comes first, nothing removed"
    human "sudo $ROOT/services/filing/timer-install.sh $E_TARGET --remove"
    part=1
  fi
  timer="$DYNDNS_UNIT@$E_NAME.timer"; svc="$DYNDNS_UNIT@$E_NAME.service"
  v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
  if [ "$v" = enabled ] || [ -d "$UNIT_DIR/$svc.d" ]; then
    fail "the public-name timer of $E_NAME is still installed: root's part comes first, nothing removed"
    human "sudo $ROOT/services/dyndns/timer-install.sh $E_TARGET --remove"
    part=1
  fi
  [ -z "$part" ] || return 1

  # 2. what goes, and the confirmation
  log "remove instance $E_NAME: compose project $E_NAME with its containers and volumes, and $E_TARGET"
  if [ -n "$bdir" ]; then
    if [ -n "$withlocal" ]; then log "... and its local backups in $bdir"; else log "kept: its local backups in $bdir"; fi
  fi
  [ -z "$bremote" ] || log "kept: its off-site copies at $bremote"
  if [ -n "$confirm" ]; then
    [ "$confirm" = "$E_NAME" ] || { fail "--confirm $confirm is not this instance's name; nothing removed"; return 1; }
  elif [ -t 0 ]; then
    IFS= read -r -p "[sovereign] Type the instance name ($E_NAME) to remove it: " v
    [ "$v" = "$E_NAME" ] || { fail "not confirmed; nothing removed"; return 1; }
  else
    fail "no terminal to confirm: --confirm $E_NAME; nothing removed"; return 1
  fi
  if [ -n "$withlocal" ] && [ -n "$bdir" ]; then
    _remove_backup_dir_ok "$bdir" || return 1
  fi

  # 3. the stack. An image of it is kept in mind first: step 4 needs one, and
  # `down` leaves the images (never --rmi: another instance may share layers).
  img="$(docker ps -a --filter "label=com.docker.compose.project=$E_NAME" --filter label=com.docker.compose.service=backend --format '{{.Image}}' 2>/dev/null | head -n1)"
  [ -n "$img" ] || img="$(docker ps -a --filter "label=com.docker.compose.project=$E_NAME" --format '{{.Image}}' 2>/dev/null | head -n1)"
  if [ -f "$E_CLONE/$ERP_COMPOSE_FILE" ]; then erp_compose down -v --remove-orphans
  else docker compose -p "$E_NAME" down -v --remove-orphans; fi \
    || { fail "compose down of $E_NAME failed; the directory is left as it is"; return 1; }
  v="$(docker ps -aq --filter "label=com.docker.compose.project=$E_NAME" 2>/dev/null | wc -l)"
  a="$(docker volume ls -q --filter "label=com.docker.compose.project=$E_NAME" 2>/dev/null | wc -l)"
  { [ "$v" -eq 0 ] && [ "$a" -eq 0 ]; } \
    || { fail "after compose down: $v container(s), $a volume(s) of $E_NAME left; the directory is left as it is"; return 1; }
  log "stack $E_NAME down: no container, no volume of it left"

  # 4. the directory. What the user cannot delete (written by a container as
  # root, or a directory without write permission) is handed back FIRST,
  # through a container of the stack's own image without network, so a
  # failure leaves the directory whole rather than half deleted.
  left="$(find "$E_TARGET" \( ! -user "$(id -u)" -o \( -type d ! -writable \) \) -print 2>/dev/null | wc -l)"
  if [ "$left" -gt 0 ]; then
    [ -n "$img" ] || {
      fail "$left path(s) under $E_TARGET cannot be deleted by $(id -un), and no image of the stack is left to hand them back; the directory is left as it is"
      human "docker run --rm --network none -v $E_TARGET:/t --entrypoint chown <an image with chown> -R $(id -u):$(id -g) /t"
      return 1
    }
    { docker run --rm --network none --user 0 -v "$E_TARGET:/t" --entrypoint chown "$img" -R "$(id -u):$(id -g)" /t >/dev/null \
      && docker run --rm --network none --user 0 -v "$E_TARGET:/t" --entrypoint chmod "$img" -R u+rwX /t >/dev/null; } \
      || { fail "handing $E_TARGET back through a container of $img failed; the directory is left as it is"; return 1; }
    log "$left path(s) the containers wrote as root handed back to $(id -un)"
  fi
  rm -rf "$E_TARGET" || true
  [ ! -e "$E_TARGET" ] || { fail "$E_TARGET is still there"; return 1; }
  log "removed: $E_TARGET"
  if [ -n "$withlocal" ] && [ -n "$bdir" ]; then
    rm -rf "$bdir" || true
    [ ! -e "$bdir" ] || { fail "local backups in $bdir NOT removed"; return 1; }
    log "removed: local backups in $bdir"
  fi

  # 5. what stays, named
  if [ -n "$bdir" ] && [ -z "$withlocal" ]; then
    log "NOT removed: local backups in $bdir"
    human "rm -rf $bdir   (when no snapshot of $E_NAME is needed any more)"
  fi
  if [ -n "$bremote" ]; then
    log "NOT removed: off-site copies at $bremote"
    human "rclone purge $bremote   (when no snapshot of $E_NAME is needed any more)"
  fi
  log "instance $E_NAME removed"
}

# A backup directory is removed only when it holds nothing but what `backup`
# writes there: snapshots, interrupted runs, the lock and the key-probe record.
_remove_backup_dir_ok() {
  local d="$1" f n
  [ -d "$d" ] || return 0
  case "$d" in /|/home|/root|"${HOME%/}") fail "refusing to remove $d"; return 1 ;; esac
  for f in "$d"/* "$d"/.[!.]*; do
    [ -e "$f" ] || continue
    n="${f##*/}"
    case "$n" in .lock|.verified|.verify.*) continue ;; esac
    [[ "$n" =~ $SNAP_RE ]] || [[ "${n%.partial}" =~ $SNAP_RE ]] \
      || { fail "$d holds $n, which backup did not write: local backups NOT removed, nothing removed"; return 1; }
  done
}

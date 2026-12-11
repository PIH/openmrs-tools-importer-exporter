#!/usr/bin/env bash
# Step 06: run the target server's backup commands (TARGET_BACKUP_CMDS, separated by ;), each shown and confirmed.
#   06-backup-target.sh [settings-file]
# When every command has run, writes $WORKDIR/backup-target.done: 14 does not start the import without it.
# A Percona backup is enough here (mysqlbackup.sh --percona-only, HAI-1327): it is what a failed import is restored from.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 06 "backup target"
require_settings TARGET_BACKUP_CMDS
clear_marker backup-target
case "$TARGET_BACKUP_CMDS" in
  *mysqlbackup.sh*) case "$TARGET_BACKUP_CMDS" in *--percona-only*) ;; *)
    echo "Note: TARGET_BACKUP_CMDS runs mysqlbackup.sh without --percona-only, so it also makes a mysqldump (about 25 more"
    echo "minutes on ZL Central). A Percona backup is enough for the target." ;; esac ;;
esac
while_this_runs "07-save-counts.sh, and 08 to 13 (mappings, lists, export, copy). The Percona backup takes about 60 minutes on ZL Central; 14 waits for it"

IFS=';' read -r -a cmds <<< "$TARGET_BACKUP_CMDS"
for cmd in "${cmds[@]}"; do
  cmd=${cmd#"${cmd%%[![:space:]]*}"}
  [ -n "$cmd" ] || continue
  tgt_cmd_write "$cmd"
done
write_marker backup-target
echo "Wrote $WORKDIR/backup-target.done (14 waits for it)."

next_step "07-save-counts.sh" "that the backup files are on the target server and look the right size"

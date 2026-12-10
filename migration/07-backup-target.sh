#!/usr/bin/env bash
# Step 07: run the target server's backup commands (TARGET_BACKUP_CMDS, separated by ;), each shown and confirmed.
#   07-backup-target.sh [settings-file]
# When every command has run, writes $WORKDIR/backup-target.done: 15 does not start the import without it.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 07 "backup target"
require_settings TARGET_BACKUP_CMDS
clear_marker backup-target
while_this_runs "08-save-counts.sh, and 09 to 14 (mappings, lists, export, copy) once 05 is done. The backup takes 60 to 80 minutes on ZL Central; 15 waits for it"

IFS=';' read -r -a cmds <<< "$TARGET_BACKUP_CMDS"
for cmd in "${cmds[@]}"; do
  cmd=${cmd#"${cmd%%[![:space:]]*}"}
  [ -n "$cmd" ] || continue
  tgt_cmd_write "$cmd"
done
write_marker backup-target
echo "Wrote $WORKDIR/backup-target.done (15 waits for it)."

next_step "08-save-counts.sh" "that the backup files are on the target server and look the right size"

#!/usr/bin/env bash
# Step 05: run the source server's backup commands (SOURCE_BACKUP_CMDS, separated by ;), each shown and confirmed.
#   05-backup-source.sh [settings-file]
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 05 "backup source"
while_this_runs "06-lock-target.sh, then 07-backup-target.sh and 08-save-counts.sh (09 to 14 follow this step)"
skip_in_test_mode "the source is never written to in test mode"
require_settings SOURCE_BACKUP_CMDS

IFS=';' read -r -a cmds <<< "$SOURCE_BACKUP_CMDS"
for cmd in "${cmds[@]}"; do
  cmd=${cmd#"${cmd%%[![:space:]]*}"}
  [ -n "$cmd" ] || continue
  src_cmd_write "$cmd"
done

next_step "06-lock-target.sh" "that the backup files are on the source server and look the right size"

#!/usr/bin/env bash
# Step 21: back up the source before it is shut down: run SOURCE_BACKUP_CMDS (separated by ;), each shown and confirmed.
#   21-backup-source.sh [settings-file]
# The source is locked since 03/04 and the migration only reads it, so one backup at the end holds what was migrated
# (HAI-1327). It must be a full backup, a mysqldump and a Percona backup (mysqlbackup.sh without --percona-only).
# It starts once 17 has copied the files (the export and the file copy read the source), and can run while 18 to 20
# run on the target. When every command has run, writes $WORKDIR/backup-source.done: 22 does not shut down the
# source without it. Skipped in test mode (and so is 22).
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 21 "backup source"
skip_in_test_mode "the source is never backed up or shut down in test mode"
require_settings SOURCE_BACKUP_CMDS

case "$SOURCE_BACKUP_CMDS" in
  *--percona-only*)
    echo "SOURCE_BACKUP_CMDS has --percona-only: the source needs a full backup (a mysqldump and a Percona backup)." >&2
    echo "Remove --percona-only from SOURCE_BACKUP_CMDS. Nothing started." >&2
    exit 1 ;;
esac
# The export (12) and the file copy (17) read the source: back it up after them, not alongside.
if ! marker_done copy-files; then
  echo "Run 17-copy-files.sh to the end first (the backup runs after the export and the file copy). Nothing started." >&2
  exit 1
fi

clear_marker backup-source
while_this_runs "18 to 20 on the target, if not done yet (22 waits for this backup)"

IFS=';' read -r -a cmds <<< "$SOURCE_BACKUP_CMDS"
for cmd in "${cmds[@]}"; do
  cmd=${cmd#"${cmd%%[![:space:]]*}"}
  [ -n "$cmd" ] || continue
  src_cmd_write "$cmd"
done
write_marker backup-source
echo "Wrote $WORKDIR/backup-source.done (22 waits for it)."

next_step "22-shutdown-source.sh" "that the backup files (the database dump and the Percona backup) are on the source server and look the right size"

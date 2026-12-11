#!/usr/bin/env bash
# Step 22: shut down the source OpenMRS (docker compose down). Refuses until 21 has backed up the source
# ($WORKDIR/backup-source.done). Skipped in test mode.
#   22-shutdown-source.sh [settings-file]
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 22 "shut down the source"
skip_in_test_mode "the source is never shut down in a test migration"
require_settings SOURCE_COMPOSE_DIR SOURCE_DOCKER SOURCE_NAME

if ! marker_done backup-source; then
  echo "Run 21-backup-source.sh to the end first (it writes the marker when every backup command has run). Nothing changed." >&2
  exit 1
fi

src_cmd_write "cd $(printf '%q' "$SOURCE_COMPOSE_DIR") && $SOURCE_DOCKER compose down"

echo "Reminders (do these by hand):"
echo "  - backups are off on the source: the mysql-backup and backup-az lines in root's crontab stay commented out [41]"
echo "  - the data warehouse: remove $SOURCE_NAME from PETL and do a zl-etl release, so the warehouse is redeployed without it"
echo "    (see HAI-1332)"
next_step "23-archive-and-clean.sh" "that the source containers are stopped"

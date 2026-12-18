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
echo "  - the data warehouse: remove $SOURCE_NAME from PETL and do a zl-etl release, so the warehouse is redeployed without it."
echo "    HAI-1337 has the full list (HSN was done in HAI-1332). In short:"
echo "    1. zl-etl: remove $SOURCE_NAME's datasource, refresh job and pipeline iteration; add the datasource to"
echo "       remove_old_server_data.sql; move any rows specific to the site (such as the inpatient census) to zl-central"
echo "    2. puppet: remove the site's restoreSite lines from the warehouse and PETL test refresh scripts, and its datasource"
echo "       from their application yml files"
echo "    3. release only after the target's backup from 20 has run, so it holds the migrated site; otherwise the old rows"
echo "       are deleted before the new ones arrive. Then release zl-etl and bump puppet (warehouse to the release, CI and"
echo "       PETL test to the next snapshot)"
echo "    4. after the first warehouse run: count all_patients and all_encounters by server and site; no $SOURCE_NAME server"
echo "       is left and zl-central has the site with about the number of patients migrated"
echo "    5. then, on the warehouse and PETL test servers: remove the site's MySQL container (and its image if nothing else"
echo "       uses it), its Percona restore directory and any leftover PETL staging tables for it"
next_step "23-archive-and-clean.sh" "that the source containers are stopped"

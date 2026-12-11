#!/usr/bin/env bash
# Step 05: lock the target: retire every target user except the migrating user and ccIntegrationUser, switch off
# search indexing and restart the target (HAI-1327: the restart drops the sessions of users who were logged in, and
# shows right away that the target comes back).
#   05-lock-target.sh [settings-file]
# Three parts, each shown and confirmed; saying no to one stops the script. Safe to run again: each part writes only
# what is not done yet (the restart is asked every time).
# If the migration is called off after this step: remove the indexing line again (or run 19) and un-retire the users
# (20's 'Temp - migrating data' query).
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 05 "lock target"
require_settings TARGET_MYSQL_CONTAINER TARGET_DB MIGRATING_USERNAME TARGET_RUNTIME_PROPERTIES TARGET_RESTART_CMD TARGET_WAIT_URL

# 1. Retire the users.
echo "--- Part 1: retire the target users"
lock_users tgt "Temp - migrating data" "$MIGRATING_USERNAME" ccIntegrationUser

# 2. Switch off hibernate search indexing listeners (the index is rebuilt in step 19).
echo "--- Part 2: indexing property in $TARGET_RUNTIME_PROPERTIES"
sudo_prefix=${TARGET_FILE_SUDO:-}
prop=hibernate.search.indexing.listeners.enabled=false
q() { printf "'%s'" "$1"; }
file=$(q "$TARGET_RUNTIME_PROPERTIES")
echo "NOTE: puppet manages this file and may overwrite the change; if the server is reconfigured by puppet before the migration ends, check the line is still there."
echo "NOTE: while it is off, nothing is indexed for search; step 19 rebuilds the index."
if run_on tgt "$sudo_prefix grep -qxF $(q "$prop") $file"; then
  echo "$prop is already in the file, nothing to write."
elif run_on tgt "$sudo_prefix grep -q '^hibernate.search.indexing.listeners.enabled=' $file"; then
  echo "The file has hibernate.search.indexing.listeners.enabled with another value; fix it by hand, then re-run." >&2
  exit 2
else
  tgt_cmd_write "{ [ -z \"\$($sudo_prefix tail -c1 $file)\" ] || echo; echo $(q "$prop"); } | $sudo_prefix tee -a $file >/dev/null"
fi

# 3. Restart: the property takes effect and logged-in users are dropped. Then wait until OpenMRS answers.
echo "--- Part 3: restart the target"
tgt_cmd_write "$TARGET_RESTART_CMD"
wait_for_target

next_step "06-backup-target.sh" "that the target's login page loads and only $MIGRATING_USERNAME and ccIntegrationUser can still log in"

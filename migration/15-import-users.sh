#!/usr/bin/env bash
# Step 15: import the users on the target server (HAI-1314).
#   15-import-users.sh [settings-file]
# Saves the uuids of the users that exist on the target before the import (needed by step 16; needs the
# counts step 13 saved), sets innodb_flush_log_at_trx_commit = 2 for the
# import, and runs importUsers.js in a docker container in tmux session "import-users" on the target,
# with the console output copied to <TARGET_SERVER_DIR>/logs/import-users-console.log. It waits for the
# session to end and prints a summary. Run it again while the session is running to see progress
# (it starts nothing then). At the end it says whether every user is imported; if some failed or are still waiting,
# it says what to do (failed files are retried only once moved from exports/failed back to exports/).
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 15 "import users on the target server"
require_settings TARGET_SERVER_DIR NODE_IMAGE TARGET_DOCKER TARGET_DB TARGET_MYSQL_CONTAINER SOURCE_NAME

q_dir=$(printf '%q' "$TARGET_SERVER_DIR")
q_exports=$(printf '%q' "$TARGET_SERVER_DIR/exports")
q_logs=$(printf '%q' "$TARGET_SERVER_DIR/logs")
q_console=$(printf '%q' "$TARGET_SERVER_DIR/logs/import-users-console.log")

# Number of user files per result folder and still waiting: "<successful> <failed> <mapped_to_existing> <waiting>".
result_counts() {
  run_on tgt "cd $q_exports 2>/dev/null || { echo 0 0 0 0; exit 0; }; for d in successful failed mapped_to_existing; do printf '%s ' \"\$(find \"\$d\" -maxdepth 1 -type f -name '*_user.json' 2>/dev/null | wc -l | tr -d ' ')\"; done; find . -maxdepth 1 -type f -name '*_user.json' | wc -l | tr -d ' '"
}
# Those counts, and the end of the console log.
show_progress() {
  local s f m w
  read -r s f m w <<<"$(result_counts)"
  echo "--- User files in $TARGET_SERVER_DIR/exports ---"
  echo "successful: $s"; echo "failed: $f"; echo "mapped_to_existing: $m"; echo "waiting (not yet processed): $w"
  echo "--- Last lines of the console log ---"
  run_on tgt "tail -n 5 $q_console 2>/dev/null; true"
}

if tmux_running tgt import-users; then
  echo "The user import is running (tmux session 'import-users' on the target server; attach with: tmux attach -t import-users)."
  show_progress
  echo
  echo "Nothing started. Run this script again to see progress."
  exit 0
fi

# Per-table and object counts of both databases: step 13 saves them before the first export.
counts="$WORKDIR/counts"
for f in source-before.txt target-before.txt target-tables-before.txt; do
  if [ ! -f "$counts/$f" ]; then
    echo "$counts/$f not found: run 13-export.sh first (it saves the counts before the export)." >&2
    exit 2
  fi
done
echo "Counts were already saved by step 13 in $counts (source-before.txt, target-before.txt, target-tables-before.txt)"

# Users on the target before the first import: step 16 must not touch their passwords.
# First line "# target=<host> db=<db> source=<SOURCE_NAME>" says which target and which site's import the list belongs to.
before="$WORKDIR/target-users-before-import.txt"
header="# target=$TARGET_HOST db=$TARGET_DB source=$SOURCE_NAME"
if [ -f "$before" ]; then
  if [ "$(head -n 1 "$before")" != "$header" ]; then
    echo "$before is from another target or site (its first line is '$(head -n 1 "$before")', current settings say '$header')." >&2
    echo "Move or delete it if it is stale, then run this script again." >&2
    exit 2
  fi
  echo "Keeping the existing $before (users that existed before the first import run; delete it only to start over)"
else
  { printf '%s\n' "$header"; tgt_sql "select uuid from users order by uuid"; } > "$before.part"
  mv "$before.part" "$before"
  echo "Saved $(grep -c -v '^#' "$before" | tr -d ' ') target user uuids in $before (uuids only)"
fi
n_before=$(grep -c -v '^\(#\|$\)' "$before" || true)

# Faster import: do not flush the InnoDB log at every commit. Reset it to 1 after step 17.
flush=$(tgt_sql "SELECT @@innodb_flush_log_at_trx_commit")
if [ "$flush" = 2 ]; then
  echo "innodb_flush_log_at_trx_commit is already 2"
else
  tgt_sql_write "SET GLOBAL innodb_flush_log_at_trx_commit = 2"
  echo "innodb_flush_log_at_trx_commit is now: $(tgt_sql "SELECT @@innodb_flush_log_at_trx_commit")"
fi

# $(id -u) and $(id -g) expand on the server (tmux runs the command there). The server dir is mounted at the same path so the host paths in the importer .env exist in the container.
node_cmd="$TARGET_DOCKER run --rm --user \"\$(id -u):\$(id -g)\" -e HOME=/tmp --network host -v $q_dir:$q_dir -w $q_dir/repo/src $NODE_IMAGE node importUsers.js"
start_in_tmux tgt import-users cmd "mkdir -p $q_logs && { $node_cmd; } 2>&1 | tee -a $q_console"

echo "Started. Waiting for it to finish, with progress every 15 s (Ctrl-C is safe: it keeps running, run this script again to see progress)."
# One file count on the target per progress line (a find in exports/): cheap next to the import. Tests set a shorter interval.
every=15
[ "${MIGRATION_UNDER_TEST:-}" != 1 ] || every=${MIGRATION_PROGRESS_SECONDS:-15}
n=0
while tmux_running tgt import-users; do
  sleep 1; n=$((n + 1))
  if [ $((n % every)) -eq 0 ]; then
    read -r p_ok p_failed p_mapped p_waiting <<<"$(result_counts)"
    p_done=$((p_ok + p_failed + p_mapped))
    echo "  ... $p_done of $((p_done + p_waiting)) users processed ($p_ok created, $p_mapped mapped to existing, $p_failed failed) after $n s"
  fi
done

echo
echo "The user import run has ended. Summary:"
show_progress
errors=$(run_on tgt "grep -c -i 'error' $q_console 2>/dev/null; true")
echo "Lines with 'error' in the console log: ${errors:-0}"
total=$(tgt_sql "select count(*) from users")
echo "Users on the target now: $total (before the first import run: $n_before, so $((total - n_before)) added)"
echo
read -r n_ok n_failed n_mapped n_waiting <<<"$(result_counts)"
if [ "$n_failed" -eq 0 ] && [ "$n_waiting" -eq 0 ]; then
  echo "All $((n_ok + n_mapped)) exported users are imported: $n_ok created, $n_mapped mapped to existing target users, none failed."
  next_step "16-copy-password-hashes.sh" "nothing failed or is waiting (above). Run 16 right away, before anyone can log in"
  exit 0
fi
echo "NOT ALL USERS ARE IMPORTED: $n_failed failed, $n_waiting still waiting."
if [ "$n_failed" -gt 0 ]; then
  echo "  Failed: the reason is in the console log ($TARGET_SERVER_DIR/logs/import-users-console.log). Fix the cause, then move the"
  echo "  files from exports/failed back to exports/ (a run imports only the files directly in exports/) and run this script again."
fi
if [ "$n_waiting" -gt 0 ]; then
  echo "  Waiting: the run stopped before it got to them. Run this script again."
fi
echo "If you accept the failures, go on with 16-copy-password-hashes.sh (before anyone can log in)."
exit 1

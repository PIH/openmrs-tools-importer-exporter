#!/usr/bin/env bash
# Step 15: import the users, then the providers, on the target server (HAI-1314).
#   15-import-users-and-providers.sh [settings-file]
# Refuses to start until the target backup (07) has finished and the counts (08) are saved. Saves the uuids of the
# users that exist on the target before the import (needed by step 16), sets innodb_flush_log_at_trx_commit = 2 for the
# import, and runs importUsers.js, then importProviders.js (providers point at users; patients, in 17, at providers),
# (importUsers again for the users that failed, as long as each pass imports some: a user fails while the user who
# created it is not imported yet) in docker containers in tmux session "import-users" on the target, with the console output copied to
# <TARGET_SERVER_DIR>/logs/import-users-console.log. It waits for the session to end, with progress every 15 s, and
# prints a summary. Ctrl-C and a lost connection leave the import running. Run it again while the session is running:
# it shows progress and waits on (it starts nothing then).
# Safe to run again: each importer reads only the files still directly in exports/ (processed files are moved into
# successful/, failed/ or mapped_to_existing/), and when no user or provider file is waiting it starts nothing.
# At the end it says whether every user and provider is imported; if some failed or are still waiting, it says what
# to do (failed files are retried only once moved from exports/failed back to exports/).
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 15 "import users and providers on the target server"
require_settings TARGET_SERVER_DIR NODE_IMAGE TARGET_DOCKER TARGET_DB TARGET_MYSQL_CONTAINER SOURCE_NAME

q_dir=$(printf '%q' "$TARGET_SERVER_DIR")
q_exports=$(printf '%q' "$TARGET_SERVER_DIR/exports")
q_logs=$(printf '%q' "$TARGET_SERVER_DIR/logs")
q_console=$(printf '%q' "$TARGET_SERVER_DIR/logs/import-users-console.log")

# The files per result folder and still waiting, for users and for providers, in one call:
# "<successful> <failed> <mapped_to_existing> <waiting>" for *_user.json, then the same for *_provider.json.
all_counts() {
  run_on tgt "cd $q_exports 2>/dev/null || { echo 0 0 0 0 0 0 0 0; exit 0; }; for t in user provider; do for d in successful failed mapped_to_existing; do printf '%s ' \"\$(find \"\$d\" -maxdepth 1 -type f -name \"*_\$t.json\" 2>/dev/null | wc -l | tr -d ' ')\"; done; printf '%s ' \"\$(find . -maxdepth 1 -type f -name \"*_\$t.json\" | wc -l | tr -d ' ')\"; done; echo"
}
# Sets u_ok u_failed u_mapped u_waiting p_ok p_failed p_mapped p_waiting.
read_counts() { read -r u_ok u_failed u_mapped u_waiting p_ok p_failed p_mapped p_waiting <<<"$(all_counts)"; }
# One progress line: "<n> of <m> users processed (...)".
progress_part() { # kind ok failed mapped waiting
  local d=$(($2 + $3 + $4))
  printf '%s of %s %s processed (%s created, %s mapped to existing, %s failed)' "$d" $((d + $5)) "$1" "$2" "$4" "$3"
}
# Those counts, and the end of the console log.
show_progress() {
  read_counts
  echo "--- User and provider files in $TARGET_SERVER_DIR/exports ---"
  echo "users:     successful: $u_ok, failed: $u_failed, mapped_to_existing: $u_mapped, waiting (not yet processed): $u_waiting"
  echo "providers: successful: $p_ok, failed: $p_failed, mapped_to_existing: $p_mapped, waiting (not yet processed): $p_waiting"
  echo "--- Last lines of the console log ---"
  run_on tgt "tail -n 5 $q_console 2>/dev/null; true"
}
# The verdict: exit 0 and point to 16 when nothing failed or is waiting, else say what to do and exit 1.
finish() {
  local total
  # Set before a start; read here when the script only waited for a run started earlier.
  [ -n "${n_before:-}" ] || n_before=$(grep -c -v '^\(#\|$\)' "$WORKDIR/target-users-before-import.txt" 2>/dev/null || true)
  total=$(tgt_sql "select count(*) from users")
  echo "Users on the target now: $total (before the first import run: $n_before, so $((total - n_before)) added)"
  echo
  read_counts
  if [ $((u_failed + u_waiting + p_failed + p_waiting)) -eq 0 ]; then
    echo "All $((u_ok + u_mapped)) exported users are imported: $u_ok created, $u_mapped mapped to existing target users, none failed."
    echo "All $((p_ok + p_mapped)) exported providers are imported: $p_ok created, $p_mapped mapped to existing target providers, none failed."
    next_step "16-copy-password-hashes.sh" "nothing failed or is waiting (above)"
    exit 0
  fi
  [ $((u_failed + u_waiting)) -eq 0 ] || echo "NOT ALL USERS ARE IMPORTED: $u_failed failed, $u_waiting still waiting."
  [ $((p_failed + p_waiting)) -eq 0 ] || echo "NOT ALL PROVIDERS ARE IMPORTED: $p_failed failed, $p_waiting still waiting."
  if [ $((u_failed + p_failed)) -gt 0 ]; then
    echo "  Failed: the reason is in the console log ($TARGET_SERVER_DIR/logs/import-users-console.log). Fix the cause, then move the"
    echo "  files from exports/failed back to exports/ (a run imports only the files directly in exports/) and run this script again."
    echo "  (A provider whose user failed fails too: fix the user first.)"
  fi
  if [ $((u_waiting + p_waiting)) -gt 0 ]; then
    echo "  Waiting: the run stopped before it got to them. Run this script again."
  fi
  echo "If you accept the failures, go on with 16-copy-password-hashes.sh (before anyone can log in)."
  exit 1
}

progress15() {
  read_counts
  [ -n "$p_waiting" ] || return 0   # the target could not be read just now
  echo "  ... $(progress_part users "$u_ok" "$u_failed" "$u_mapped" "$u_waiting"); $(progress_part providers "$p_ok" "$p_failed" "$p_mapped" "$p_waiting") after $1 s"
}
# Waits for the session to end (progress every 15 s; a lost connection is retried), then the summary and the verdict.
wait_and_report() {
  wait_for_session tgt import-users 15 progress15 || exit $?
  echo
  echo "The user and provider import run has ended. Summary:"
  show_progress
  local errors; errors=$(run_on tgt "grep -c -i 'error' $q_console 2>/dev/null; true") || errors="?"
  echo "Lines with 'error' in the console log: ${errors:-0}"
  finish
}

if tmux_running tgt import-users; then
  echo "The user and provider import is running (tmux session 'import-users' on the target server; attach with: tmux attach -t import-users)."
  show_progress
  echo
  echo "Nothing started. Waiting for it to end, with progress every 15 s (Ctrl-C is safe: the import keeps running)."
  wait_and_report
fi

# The import must not start before the target backup (07) has finished: it may run alongside the export (HAI-1327).
if ! marker_done backup-target; then
  echo "The target backup has not finished: $WORKDIR/backup-target.done is missing (or was written for another target, site or mode)." >&2
  echo "Run 07-backup-target.sh to the end first (it writes the marker when every backup command has run). Nothing started." >&2
  exit 2
fi
echo "The target backup has finished ($(sed -n 2p "$WORKDIR/backup-target.done"))."

# Per-table and object counts of both databases: step 08 saves them before the import.
counts="$WORKDIR/counts"
for f in source-before.txt target-before.txt target-tables-before.txt; do
  if [ ! -f "$counts/$f" ]; then
    echo "$counts/$f not found: run 08-save-counts.sh first (it saves the counts before the import)." >&2
    exit 2
  fi
done
echo "Counts were already saved by step 08 in $counts (source-before.txt, target-before.txt, target-tables-before.txt)"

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

# Nothing waiting: an earlier run processed every file (or 14 copied none). Start nothing; say where things stand.
read_counts
if [ $((u_waiting + p_waiting)) -eq 0 ]; then
  if [ $((u_ok + u_failed + u_mapped + p_ok + p_failed + p_mapped)) -eq 0 ]; then
    echo "No user or provider files in $TARGET_SERVER_DIR/exports: run 14-copy-exports.sh first." >&2
    exit 1
  fi
  echo "No user or provider file is waiting in $TARGET_SERVER_DIR/exports: nothing to import, nothing started."
  show_progress
  finish
fi

# Faster import: do not flush the InnoDB log at every commit. Reset it to 1 after step 17.
flush=$(tgt_sql "SELECT @@innodb_flush_log_at_trx_commit")
if [ "$flush" = 2 ]; then
  echo "innodb_flush_log_at_trx_commit is already 2"
else
  tgt_sql_write "SET GLOBAL innodb_flush_log_at_trx_commit = 2"
  echo "innodb_flush_log_at_trx_commit is now: $(tgt_sql "SELECT @@innodb_flush_log_at_trx_commit")"
fi

# $(id -u) and $(id -g) expand on the server (tmux runs the command there). The server dir is mounted at the same path so the host paths in the importer .env exist in the container.
# Providers after users: a provider points at its user.
node_cmd() { printf '%s' "$TARGET_DOCKER run --rm --user \"\$(id -u):\$(id -g)\" -e HOME=/tmp --network host -v $q_dir:$q_dir -w $q_dir/repo/src $NODE_IMAGE node $1.js"; }
# A user whose creator is another user of this export fails while that creator is not imported yet (creator cannot be
# null), so failed users are moved back and imported again, as long as each pass imports some of them. Then the providers.
retry_users="prev=; pass=1; while :; do n=\$(find $q_exports/failed -maxdepth 1 -name '*_user.json' | wc -l); [ \"\$n\" -gt 0 ] || break; if [ -n \"\$prev\" ] && [ \"\$n\" -ge \"\$prev\" ]; then echo \"\$n user(s) still failed and the last pass imported none of them: no more retries\"; break; fi; prev=\$n; pass=\$((pass + 1)); echo \"Retrying \$n failed user(s), pass \$pass (a user fails while the user who created it is not imported yet)\"; find $q_exports/failed -maxdepth 1 -name '*_user.json' -exec mv -t $q_exports {} +; $(node_cmd importUsers); done"
start_in_tmux tgt import-users cmd "mkdir -p $q_logs && { $(node_cmd importUsers) && $retry_users && $(node_cmd importProviders); } 2>&1 | tee -a $q_console"

echo "Started. Waiting for it to finish, with progress every 15 s. Ctrl-C is safe, and so is a lost connection: it keeps"
echo "running in tmux on the target; run this script again to see progress."
wait_and_report

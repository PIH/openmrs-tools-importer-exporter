#!/usr/bin/env bash
# Step 17: import patients (two passes) and relationships on the target server (HAI-1309).
#   17-import-patients-and-relationships.sh [settings-file]
# Needs the providers imported (15 does that, after the users): it refuses while provider files wait in exports/, and
# asks first when some failed. Starts importPatients.js, importPatients.js (the second pass retries what failed in
# the first) and importRelationships.js, one after the other, in one docker container run each, in tmux session
# "import-patients" on the target, with the console output copied to
# <TARGET_SERVER_DIR>/logs/import-patients-console.log. It waits for the session to end, with a progress line every
# 60 s; Ctrl-C (e.g. before hibernating the laptop) and a lost connection leave the import running. Run it again while
# the session runs: it shows progress (successful/failed/left of the current patient pass, and the failure classes in the
# importer's app.log) and waits on. Once the session has ended, it sets innodb_flush_log_at_trx_commit back to 1 and
# counts the patient files still in exports/failed: none means the import is done (it names step 18, without running it);
# otherwise it offers another run to retry them (it moves the previous console log aside). The failed patient files are
# moved back between the two patient passes.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
settings_arg=${1:-}
load_settings "$settings_arg"
step_header 17 "import patients and relationships on the target server"
require_settings TARGET_SERVER_DIR NODE_IMAGE TARGET_DOCKER TARGET_DB TARGET_MYSQL_CONTAINER

q_dir=$(printf '%q' "$TARGET_SERVER_DIR")
q_logs=$(printf '%q' "$TARGET_SERVER_DIR/logs")
q_console=$(printf '%q' "$TARGET_SERVER_DIR/logs/import-patients-console.log")
q_applog=$(printf '%q' "$TARGET_SERVER_DIR/logs/app.log")
q_done=$(printf '%q' "$TARGET_SERVER_DIR/logs/import-patients.done")

# Counts for the current patient pass: everything after the last "Starting import of N patient files" line
# of importPatients.js ("Successfully processed patient from file ..." and "File ... moved to ... due to errors." per file).
show_progress() {
  local counts total ok failed
  counts=$(run_on tgt "awk '/Starting import of [0-9]+ patient files/ { n = \$0; sub(/.*Starting import of /, \"\", n); sub(/ patient files.*/, \"\", n); total = n; ok = 0; failed = 0; seen = 1 } /Successfully processed patient from file/ { ok++ } /moved to .* due to errors/ { failed++ } END { if (seen) print total, ok, failed }' $q_console 2>/dev/null; true")
  if [ -z "$counts" ]; then
    echo "No patient pass started yet (no 'Starting import of N patient files' line in the console log)."
  else
    read -r total ok failed <<<"$counts"
    echo "--- Current patient pass (from the console log: 'Successfully processed patient', 'moved to ... due to errors', 'Starting import of N patient files') ---"
    echo "successful: $ok"; echo "failed: $failed"; echo "left: $((total - ok - failed)) (of $total files in this pass)"
  fi
  echo "--- Failure classes in $TARGET_SERVER_DIR/logs/app.log (count, class) ---"
  run_on tgt "grep -ohE 'DrugOrder\.[A-Za-z.]+|Obs\.[A-Za-z.]+|Order\.[A-Za-z.]+|Visit\.[A-Za-z]+|Encounter\.[A-Za-z]+|AmbiguousOrder[A-Za-z]*|MissingRequired[A-Za-z]*|TransientObject[A-Za-z]*|status code [0-9]+' $q_applog 2>/dev/null | sort | uniq -c; true"
  echo "--- Last lines of the console log ---"
  run_on tgt "tail -n 3 $q_console 2>/dev/null; true"
}

# One line: the current stage and, for a patient pass, its counts from the console log (as show_progress reads them)
# and the importer's last rate.
progress17() {
  local line
  line=$(run_on tgt "awk '/Starting import of [0-9]+ patient files/ { n = \$0; sub(/.*Starting import of /, \"\", n); sub(/ patient files.*/, \"\", n); total = n; ok = 0; failed = 0; pass++; rate = \"\" } /Successfully processed patient from file/ { ok++ } /moved to .* due to errors/ { failed++ } /patients\\/s\\)/ { r = \$0; sub(/.*\\(/, \"\", r); sub(/\\).*/, \"\", r); rate = r } END { if (pass) printf \"patient pass %d: %d of %d processed (%d successful, %d failed)%s%s\", pass, ok + failed, total, ok, failed, (rate == \"\" ? \"\" : \", \" rate), (pass == 2 && ok + failed >= total ? \"; now the relationships\" : \"\") }' $q_console 2>/dev/null; true" 2>/dev/null) || return 0
  echo "  ... ${line:-starting} after $1 s"
}
# Waits for the session to end (progress every 60 s; a lost connection is retried), then runs this script again: with
# the session ended it prints the summary, sets flush back to 1 and offers another pass.
wait_for_patients() {
  wait_for_session tgt import-patients 60 progress17 || exit $?
  echo
  echo "The import session has ended. Running this script again for the summary:"
  exec "$here/17-import-patients-and-relationships.sh" "$settings_arg"
}

if tmux_running tgt import-patients; then
  echo "The patient import is running (tmux session 'import-patients' on the target server; attach with: tmux attach -t import-patients)."
  show_progress
  echo
  echo "Nothing started. Waiting for it to end, with progress every 60 s (Ctrl-C is safe: the import keeps running)."
  while_this_runs "18-copy-files.sh (19 waits for both)"
  wait_for_patients
fi

if tmux_running tgt import-users; then
  echo "The user import is still running (tmux session 'import-users' on the target server). Wait for it to end (15-import-users-and-providers.sh shows progress)." >&2
  exit 1
fi
refuse_while_running tgt "the verification must not run during the import (19-verify.sh shows its progress)" verify


# Start another pass (or the first one): called after the previous run's marker/console log were handled.
restart_needed=0
if remote_test tgt "[ -f $q_done ]"; then
  echo "The patient import has finished (both patient passes, relationships). Summary:"
  show_progress
  echo
  flush=$(tgt_sql "SELECT @@innodb_flush_log_at_trx_commit")
  if [ "$flush" != 1 ]; then
    echo "Setting innodb_flush_log_at_trx_commit back to 1 (it was set to 2 for the imports)."
    tgt_sql_write "SET GLOBAL innodb_flush_log_at_trx_commit = 1"
  fi
  echo "innodb_flush_log_at_trx_commit is now: $(tgt_sql "SELECT @@innodb_flush_log_at_trx_commit")"
  # The second patient pass already retried the first pass's failures: what is left in exports/failed failed twice.
  still_failed=$(run_on tgt "find $(printf '%q' "$TARGET_SERVER_DIR/exports/failed") -maxdepth 1 -type f -name '*_patient.json' 2>/dev/null | wc -l | tr -d ' '")
  echo
  if [ "${still_failed:-0}" -eq 0 ]; then
    echo "All patient files are imported: none are left in $TARGET_SERVER_DIR/exports/failed. The patient import is done."
    next_step "18-copy-files.sh" "innodb_flush_log_at_trx_commit is 1 above"
    exit 0
  fi
  echo "$still_failed patient file(s) still failed after both patient passes (in $TARGET_SERVER_DIR/exports/failed; failure classes above)."
  echo "Another run retries only these $still_failed file(s), so it helps only once the cause is fixed (e.g. a fix deployed or the"
  echo "source data corrected). If nothing has changed, answer n and decide what to do with them; the import is otherwise done."
  # Answering no here ends the step: nothing is changed.
  if ! ( confirm "start another run that retries the $still_failed failed patient file(s) and imports the relationships again (the console log is moved aside)" ); then
    next_step "18-copy-files.sh" "innodb_flush_log_at_trx_commit is 1 above; $still_failed patient file(s) failed (exports/failed, failure classes above)"
    exit 0
  fi
  restart_needed=1
elif remote_test tgt "[ -s $q_console ]"; then
  echo "The session 'import-patients' is not running and the import did not finish (no finished marker; the console log exists). Summary so far:"
  show_progress
  echo "Read the console log ($TARGET_SERVER_DIR/logs/import-patients-console.log) for the cause. Files already imported are in exports/successful and are not read again."
  confirm "start another import pass (the console log is moved aside)"
  restart_needed=1
fi
# Patients' encounters point at providers: 15 imports them (after the users). Not yet run, or stopped early: refuse.
q_exp=$(printf '%q' "$TARGET_SERVER_DIR/exports")
read -r prov_waiting prov_failed <<<"$(run_on tgt "cd $q_exp 2>/dev/null || { echo 0 0; exit 0; }; echo \"\$(find . -maxdepth 1 -type f -name '*_provider.json' | wc -l | tr -d ' ') \$(find failed -maxdepth 1 -type f -name '*_provider.json' 2>/dev/null | wc -l | tr -d ' ')\"")"
if [ "${prov_waiting:-0}" -gt 0 ]; then
  echo "$prov_waiting provider file(s) are still waiting in $TARGET_SERVER_DIR/exports: the providers are not imported yet." >&2
  echo "Run 15-import-users-and-providers.sh (it imports the users, then the providers) until it says all providers are imported. Nothing started." >&2
  exit 1
fi
if [ "${prov_failed:-0}" -gt 0 ]; then
  echo "WARNING: $prov_failed provider(s) failed to import (exports/failed/*_provider.json; 15-import-users-and-providers.sh says what to do)."
  echo "Encounters of those providers will fail or lose their provider."
  confirm "start the patient import anyway"
fi

if [ "$restart_needed" = 1 ]; then
  tgt_work_write "rm -f $q_done && { [ ! -f $q_console ] || mv $q_console $q_logs/import-patients-console.\$(date +%Y%m%d-%H%M%S).log; }"
  # The restarted run needs the faster setting again.
  if [ "$(tgt_sql "SELECT @@innodb_flush_log_at_trx_commit")" != 2 ]; then tgt_sql_write "SET GLOBAL innodb_flush_log_at_trx_commit = 2"; fi
fi

# $(id -u) and $(id -g) expand on the server (tmux runs the command there). The server dir is mounted at the same path so the host paths in the importer .env exist in the container.
node_cmd() { printf '%s' "$TARGET_DOCKER run --rm --user \"\$(id -u):\$(id -g)\" -e HOME=/tmp --network host -v $q_dir:$q_dir -w $q_dir/repo/src $NODE_IMAGE node $1.js"; }
# The importer reads <exports>/*_patient.json and moves failures to <exports>/failed: between the two patient passes the
# failed patient files are copied to <TARGET_SERVER_DIR>/patients-failed-pass1 and moved back to <exports> (nothing to move is fine).
q_pass1=$(printf '%q' "$TARGET_SERVER_DIR/patients-failed-pass1")
retry_prep="{ mkdir -p $q_pass1; cp $q_exp/failed/*_patient.json $q_pass1/ 2>/dev/null; find $q_exp/failed -maxdepth 1 -name '*_patient.json' -exec mv -t $q_exp {} + 2>/dev/null; true; }"
chain="$(node_cmd importPatients) && $retry_prep && $(node_cmd importPatients) && $(node_cmd importRelationships)"
start_in_tmux tgt import-patients cmd "mkdir -p $q_logs && rm -f $q_done && { $chain && touch $q_done; } 2>&1 | tee -a $q_console"

while_this_runs "18-copy-files.sh (19 waits for both)"
echo "Started. It takes hours; this script waits, with progress every 60 s. Ctrl-C is safe, and so is a lost connection"
echo "or the laptop sleeping: the import keeps running in tmux on the target. Run this script again to see progress."
wait_for_patients

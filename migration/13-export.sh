#!/usr/bin/env bash
# Step 13: export users, providers, patients and relationships on the source server.
#   13-export.sh [settings-file]
# Runs the importer's export scripts in a docker container inside tmux session "export" on the source
# (it only reads the source through REST and writes JSON under <SOURCE_SERVER_DIR>/exports), with the
# console output copied to <SOURCE_SERVER_DIR>/logs/export-console.log. It waits for the session to end, with a
# progress line every 60 s (exported files per type); Ctrl-C and a lost connection leave the export running. Run it
# again while the session runs: it shows progress and waits on (it starts nothing then). Once the session has ended
# (or when run after it ended) it says whether the export finished (logs/export.done) or stopped early, and offers to
# retry the failures only (the exporter skips what is already exported) or to clear everything and start over.
# Before the first start it saves object counts of the source and target databases (and per-table
# counts of the target) in $WORKDIR/counts/ for the verification step; existing files are kept.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
settings_arg=${1:-}
load_settings "$settings_arg"
step_header 13 "export from the source server"
require_settings SOURCE_SERVER_DIR NODE_IMAGE SOURCE_DOCKER SOURCE_NAME DOSSIER_PREFIX

q_dir=$(printf '%q' "$SOURCE_SERVER_DIR")
q_exports=$(printf '%q' "$SOURCE_SERVER_DIR/exports")
q_logs=$(printf '%q' "$SOURCE_SERVER_DIR/logs")
q_console=$(printf '%q' "$SOURCE_SERVER_DIR/logs/export-console.log")
# Written when all four exporters ran to the end (like 17's and 19's markers); a run that stops early leaves none.
q_done=$(printf '%q' "$SOURCE_SERVER_DIR/logs/export.done")

# Last "Export summary" lines (the console log, else any log file) and the number of exported json files per type
# (the exporters write <uuid>_user.json, _provider.json, _patient.json, _relationship.json flat in exports/).
show_progress() {
  echo "--- Export summary lines (latest) ---"
  run_on src "if [ -f $q_console ]; then grep -h 'Export summary' $q_console | tail -n 5; else grep -rh 'Export summary' $q_logs 2>/dev/null | tail -n 5; fi; true"
  echo "--- Exported json files per type ---"
  run_on src "$(export_counts_cmd "$SOURCE_SERVER_DIR/exports")" | sed 's/ \([0-9]*\)$/: \1/'
}

# One line: the exported json files per type so far.
progress13() {
  local line
  line=$(run_on src "$(export_counts_cmd "$SOURCE_SERVER_DIR/exports")" 2>/dev/null | awk '{ printf "%s%s %s", (NR > 1 ? ", " : ""), $1, $2 }') || return 0
  echo "  ... exported so far: ${line:-nothing yet} after $1 s"
}
# Waits for the session to end (progress every 60 s; a lost connection is retried), then runs this script again: with
# the session ended it prints the summary and offers a retry, a fresh start, or the next step.
wait_for_export() {
  wait_for_session src export 60 progress13 || exit $?
  echo
  echo "The export session has ended. Running this script again for the summary:"
  exec "$here/13-export.sh" "$settings_arg"
}

if tmux_running src export; then
  echo "The export is running (tmux session 'export' on the source server; attach with: tmux attach -t export)."
  show_progress
  echo
  echo "Nothing started. Waiting for it to end, with progress every 60 s (Ctrl-C is safe: the export keeps running)."
  wait_for_export
fi

# The dossier number sequence 08 copied must still match: if the source moved on, someone could still register
# patients there (04 not run, or run before 03), and the target would hand out those dossier numbers again.
seq_sql="select next_sequence_value from idgen_seq_id_gen where prefix=$(sql_quote "$DOSSIER_PREFIX")"
src_seq=$(src_sql "$seq_sql" | head -n 1)
tgt_seq=$(tgt_sql "$seq_sql" | head -n 1)
if [ "$src_seq" != "$tgt_seq" ]; then
  echo "Dossier sequence (prefix $DOSSIER_PREFIX) differs: source next_sequence_value '$src_seq', target '$tgt_seq'."
  if [ "$MIGRATION_MODE" = real ]; then
    echo "The source handed out dossier numbers after 08 copied the sequence. Find out who can still use the source (run 03 and 04 again), then run 08 again before exporting. Nothing started." >&2
    exit 2
  fi
  echo "WARNING (test mode, the source is not locked): continuing. In real mode this stops the export."
else
  echo "Dossier sequence (prefix $DOSSIER_PREFIX) matches on both sides: $src_seq."
fi

# Review warnings in the export log against the two report CSVs (every warning is in exactly one of them):
# A = warning lines in app.log; B = rows in source-data-review*.csv; C = changed cases (distinct rule,list,uuid)
# with a review note in source-data-fixes*.csv. Reports only.
review_py='import csv, glob
b = sum(sum(1 for _ in csv.DictReader(open(f, newline="", encoding="utf-8"))) for f in glob.glob("source-data-review*.csv"))
c = set()
for f in glob.glob("source-data-fixes*.csv"):
    rd = csv.DictReader(open(f, newline="", encoding="utf-8"))
    if not {"rule", "list", "uuid", "review"} <= set(rd.fieldnames or []):
        raise SystemExit(1)
    for r in rd:
        if r["review"]:
            c.add((r["rule"], r["list"], r["uuid"]))
print(b, len(c))'
review_check() {
  local a bc b c
  a=$(run_on src "grep -h WARN $q_logs/app.log 2>/dev/null | grep -c 'left as it is\\|left as they are\\|(review)'; true" | head -n 1)
  bc=$(run_on src "cd $q_logs 2>/dev/null && python3 -I -c $(printf '%q' "$review_py") 2>/dev/null; true" | tail -n 1)
  a=${a:-0}
  if ! [[ $a =~ ^[0-9]+$ && $bc =~ ^[0-9]+\ [0-9]+$ ]]; then
    echo "review warnings in export app.log: $a; could not read the report CSVs - check them by hand (source-data-review*.csv, source-data-fixes*.csv in $SOURCE_SERVER_DIR/logs)"
    return 0
  fi
  read -r b c <<<"$bc"
  echo "review warnings in export app.log: $a; rows in source-data-review*.csv: $b; changed cases with a review note in source-data-fixes*.csv: $c (B + C should equal A)"
  if [ $((b + c)) -ne "$a" ]; then
    echo "DOES NOT ADD UP ($b + $c is not $a) - look at the export app.log review lines"
  fi
}
# HAI-1328: encounters dated outside their visit, which the target imports without it (row count only).
outside_visit_check() {
  local n
  n=$(run_on src "cd $q_logs 2>/dev/null || exit 0; t=0; for f in encounters-outside-visit*.csv; do [ -f \"\$f\" ] || continue; t=\$(( t + \$(wc -l < \"\$f\") - 1 )); done; echo \$t" | tail -n 1)
  echo "encounters outside their visit (imported without it, see encounters-outside-visit*.csv): ${n:-0}"
}
# Put the site name on the CSV reports (idempotent); asks only when there is something to rename.
suffix_csvs() {
  local pending; pending=$(run_on src "$(csv_suffix_pending_cmd "$SOURCE_SERVER_DIR/logs")")
  [ -n "$pending" ] || return 0
  echo "Rename the CSV reports to add the site name (this only renames files; it does not re-run the export):"
  printf '%s\n' "$pending" | while IFS= read -r f; do echo "  $f -> ${f%.csv}-$SOURCE_NAME.csv"; done
  src_work_write "$(csv_suffix_cmd "$SOURCE_SERVER_DIR/logs")"
}

# Previous run: exports or logs present.
if remote_test src "[ -n \"\$(ls -A $q_exports $q_logs 2>/dev/null)\" ]"; then
  finished=0
  if remote_test src "[ -f $q_done ]"; then
    finished=1
    echo "The export has finished: all four exporters ran to the end (tmux session 'export' has ended). Summary:"
  else
    echo "The export is not running and did not finish (no finished marker): it stopped early or was stopped."
    echo "Read the console log ($SOURCE_SERVER_DIR/logs/export-console.log) for the cause. Summary so far:"
  fi
  show_progress
  review_check
  outside_visit_check
  suffix_csvs
  echo
  if [ "$finished" = 1 ]; then
    answer=$(ask "r = re-run (retries only the failures), c = clear exports and logs and start fresh, anything else = the export is done [r/c]:")
  else
    answer=$(ask "r = re-run (retries only the failures), c = clear exports and logs and start fresh, anything else = stop [r/c]:")
  fi
  case "$answer" in
    r|R) ;;
    c|C)
      # Counts below stay valid: they describe the databases, not the exports.
      src_work_write "rm -rf $q_exports $q_logs && mkdir -p $q_exports $q_logs" ;;
    *)
      if [ "$finished" = 1 ]; then
        next_step "14-copy-exports.sh" "no failures in the Export summary lines above (or run this script again and answer r to retry them)"
        exit 0
      fi
      echo "Stopping, nothing changed."; exit 1 ;;
  esac
fi

# Object counts for the verification step: counts only, saved on this machine. Kept if they exist.
counts="$WORKDIR/counts"
mkdir -p "$counts"
count_sql=$(cat "$here/../tools/omrs_object_count.sql")
table_sql() { # prints a select with one row per table: name, exact row count
  local db=$1 tables t sql=""
  tables=$(tgt_sql "select table_name from information_schema.tables where table_schema = '$db' and table_type = 'BASE TABLE' order by table_name")
  for t in $tables; do sql="${sql}select '$t', count(*) from \`$t\` union all "; done
  printf '%s' "${sql% union all }"
}
if [ -f "$counts/source-before.txt" ]; then
  echo "Keeping the existing $counts/source-before.txt (delete it to save new counts)"
else
  echo "Saving object counts of the source database (tools/omrs_object_count.sql)"
  _dim "[source SQL] tools/omrs_object_count.sql (read-only)"
  _mysql_run src "$count_sql" > "$counts/source-before.txt.part"; mv "$counts/source-before.txt.part" "$counts/source-before.txt"
fi
if [ -f "$counts/target-before.txt" ]; then
  echo "Keeping the existing $counts/target-before.txt (delete it to save new counts)"
else
  echo "Saving object counts of the target database (tools/omrs_object_count.sql)"
  _dim "[target SQL] tools/omrs_object_count.sql (read-only)"
  _mysql_run tgt "$count_sql" > "$counts/target-before.txt.part"; mv "$counts/target-before.txt.part" "$counts/target-before.txt"
fi
if [ -f "$counts/target-tables-before.txt" ]; then
  echo "Keeping the existing $counts/target-tables-before.txt (delete it to save new counts)"
else
  echo "Saving per-table row counts of the target database (same format as tools/table-counts.sh)"
  tsql=$(table_sql "${TARGET_DB:?TARGET_DB not set}")
  _dim "[target SQL] select '<table>', count(*) from <table> union all ... (one per table)"
  _mysql_run tgt "$tsql" > "$counts/target-tables-before.txt.part"; mv "$counts/target-tables-before.txt.part" "$counts/target-tables-before.txt"
fi
echo "Counts in $counts: $(wc -l < "$counts/source-before.txt" | tr -d ' ') source, $(wc -l < "$counts/target-before.txt" | tr -d ' ') target, $(wc -l < "$counts/target-tables-before.txt" | tr -d ' ') target tables"

# $(id -u) and $(id -g) expand on the server (tmux runs the command there). The server dir is mounted at the same path so the host paths in the importer .env (exports, logs, lists) exist in the container.
node_cmd="$SOURCE_DOCKER run --rm --user \"\$(id -u):\$(id -g)\" -e HOME=/tmp --network host -v $q_dir:$q_dir -w $q_dir/repo/src $NODE_IMAGE sh -c 'node exportUsers.js && node exportProviders.js && node exportPatients.js && node exportRelationships.js'"
start_in_tmux src export work "mkdir -p $q_logs && rm -f $q_done && { $node_cmd && touch $q_done; } 2>&1 | tee -a $q_console"

echo "Started. Waiting for it to finish, with progress every 60 s. Ctrl-C is safe, and so is a lost connection: it keeps"
echo "running in tmux on the source server; run this script again to see progress and wait on."
echo "To watch it live: tmux attach -t export on the source server (Ctrl-b d leaves it running)."
wait_for_export

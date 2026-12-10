#!/usr/bin/env bash
# Step 19: verify the import (HAI-1309).
#   19-verify.sh [settings-file]
# Starts verifyPatients.js, verifyRelationships.js, verifyUsers.js and verifyComplexObs.js one after the other
# (a failing verifier does not stop the next ones), then verifyUsers.js again for each entry of EARLIER_IMPORTS
# (exportsdir|usermappings|facilityuuid, separated by ;; both paths must be under TARGET_SERVER_DIR, the only directory the node container mounts), in tmux session "verify" on the target, with the console
# output copied to <TARGET_SERVER_DIR>/logs/verify-console.log. The verifiers only read the target through REST.
# It waits for the session to end, with a progress line every 60 s (the verifier running; for verifyPatients, the
# patient files verified, with differences and left, from the exports directories); Ctrl-C and a lost connection leave
# the verification running. Run it again while it runs: it shows the progress and waits on. Once it has ended, it prints
# the per-table count differences against the counts saved by step 08, the object counts before and after, and the row
# counts of the report CSVs in the target logs, and the patients per Health Center value on the target. It prints, it
# does not judge: you read the numbers. It refuses to start the verifiers until 18 has finished
# ($WORKDIR/copy-files.done): verifyComplexObs needs the files. Step 20 can start as soon as the verifiers have
# ended (logs/verify.done), while this script is still printing the summary (HAI-1327).
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
settings_arg=${1:-}
load_settings "$settings_arg"
step_header 19 "verify the import"
require_settings TARGET_SERVER_DIR NODE_IMAGE TARGET_DOCKER TARGET_DB TARGET_MYSQL_CONTAINER SOURCE_NAME \
  HEALTH_CENTER_ATTRIBUTE_TYPE_UUID SOURCE_FACILITY_UUID

# EARLIER_IMPORTS paths must be under TARGET_SERVER_DIR: only that directory is mounted in the node container. Checked before anything starts.
IFS=';' read -r -a entries <<<"${EARLIER_IMPORTS:-}"
for entry in "${entries[@]}"; do
  [ -n "${entry// /}" ] || continue
  IFS='|' read -r e_dir e_map e_fac <<<"$entry"
  if [ -z "$e_dir" ] || [ -z "$e_map" ] || [ -z "$e_fac" ]; then
    echo "EARLIER_IMPORTS entry '$entry' must be exportsdir|usermappings|facilityuuid" >&2; exit 2
  fi
  for p in "$e_dir" "$e_map"; do
    case "$p" in
      "${TARGET_SERVER_DIR%/}"/*) ;;
      *) echo "EARLIER_IMPORTS entry '$entry': '$p' is not under TARGET_SERVER_DIR ($TARGET_SERVER_DIR); the node container only sees that directory. Copy it there." >&2; exit 2 ;;
    esac
  done
done

q_dir=$(printf '%q' "$TARGET_SERVER_DIR")
q_logs=$(printf '%q' "$TARGET_SERVER_DIR/logs")
q_console=$(printf '%q' "$TARGET_SERVER_DIR/logs/verify-console.log")
q_done=$(printf '%q' "$TARGET_SERVER_DIR/logs/verify.done")
counts="$WORKDIR/counts"

# Row counts (header excluded) of the report files in the target logs; "absent" when there is none.
csv_row_counts() {
  local patterns="source-data-fixes*.csv source-data-review*.csv encounters-outside-visit*.csv visits-before-birthdate*.csv invalid-identifiers*.csv verify-users*.csv complex-obs-missing*.csv verify-failures*.csv"
  run_on tgt "cd $q_logs 2>/dev/null || { echo 'no logs directory: $TARGET_SERVER_DIR/logs'; exit 0; }; for p in $patterns; do found=0; for f in \$p; do [ -f \"\$f\" ] || continue; found=1; echo \"\$f: \$(( \$(wc -l < \"\$f\") - 1 )) rows\"; done; [ \$found = 1 ] || echo \"\$p: absent\"; done" | absent_reasons
}

# Says why a report file is absent: most are written elsewhere, or only when there is something to report.
absent_reasons() {
  local line
  while IFS= read -r line; do
    case "$line" in
      source-data-fixes\*.csv:\ absent|source-data-review\*.csv:\ absent|encounters-outside-visit\*.csv:\ absent)
        echo "$line (written on the source server by the export, not here; step 24 copies it into source-logs/)" ;;
      visits-before-birthdate\*.csv:\ absent) echo "$line (none: written only when a patient has visits before their birthdate)" ;;
      invalid-identifiers\*.csv:\ absent) echo "$line (none: written only when the import had to change an identifier)" ;;
      verify-users\*.csv:\ absent) echo "$line (none: written only when a user has a problem)" ;;
      verify-failures\*.csv:\ absent) echo "$line (none: written only when a patient fails verification)" ;;
      complex-obs-missing\*.csv:\ absent) echo "$line (verifyComplexObs did not run: it always writes this file, header only when nothing is missing)" ;;
      *) echo "$line" ;;
    esac
  done
}

# Put the site name on the CSV reports in the target logs (idempotent); asks only when there is something to rename.
suffix_csvs() {
  local pending; pending=$(run_on tgt "$(csv_suffix_pending_cmd "$TARGET_SERVER_DIR/logs")")
  [ -n "$pending" ] || return 0
  echo "Rename the CSV reports to add the site name (this only renames files; it does not re-run the verification):"
  printf '%s\n' "$pending" | while IFS= read -r f; do echo "  $f -> ${f%.csv}-$SOURCE_NAME.csv"; done
  tgt_work_write "$(csv_suffix_cmd "$TARGET_SERVER_DIR/logs")"
}

# Non-voided patients on the target per Health Center value (the value is a location id), the source facility marked.
health_center_counts() {
  local hc rows fac_id value count mark
  echo "--- Patients per Health Center value on the target (value is the location id) ---"
  hc=$(sql_quote "$HEALTH_CENTER_ATTRIBUTE_TYPE_UUID")
  rows=$(tgt_sql "select pa.value, count(*) from patient p join person_attribute pa on pa.person_id = p.patient_id and pa.voided = 0 join person_attribute_type t on t.person_attribute_type_id = pa.person_attribute_type_id and t.uuid = $hc where p.voided = 0 group by pa.value order by count(*) desc, pa.value")
  fac_id=$(tgt_sql "select location_id from location where uuid = $(sql_quote "$SOURCE_FACILITY_UUID")" | head -n 1)
  [ -n "$fac_id" ] || echo "(the source facility $SOURCE_FACILITY_UUID is not a location on the target, so no row can be marked)"
  if [ -z "$rows" ]; then echo "(no patient has a Health Center value)"; fi
  printf 'value\tpatients\n'
  while IFS=$'\t' read -r value count; do
    [ -n "$value" ] || continue
    mark=""; [ "$value" != "$fac_id" ] || mark="   <-- source facility"
    printf '%s\t%s%s\n' "$value" "$count" "$mark"
  done <<<"$rows"
}

report() {
  echo "--- Verifier results in the console log ---"
  run_on tgt "echo \"patients verified OK: \$(grep -c 'verified successfully' $q_console 2>/dev/null)\"; echo \"patients with differences: \$(grep -c 'Verification failed for patient' $q_console 2>/dev/null)\"; grep -h -e 'Complex obs check:' -e 'Complex obs check failed' $q_console 2>/dev/null; true"
  run_on tgt "n() { find $q_dir/exports/\$1 -maxdepth 1 -name '*_patient.json' 2>/dev/null | wc -l | tr -d ' '; }; echo \"verify: verified \$(n verified), failed verification \$(n failed_verification), not verified \$(n successful)\""
  mkdir -p "$counts"
  local f
  for f in target-before.txt source-before.txt target-tables-before.txt; do
    [ -f "$counts/$f" ] || { echo "$counts/$f not found: step 08 saves it before the import." >&2; exit 1; }
  done
  echo "--- Per-table row counts of the target now compared with before the import (tools/table-counts.sh diff: table, before, after, change) ---"
  local tables t sql=""
  tables=$(tgt_sql "select table_name from information_schema.tables where table_schema = '$TARGET_DB' and table_type = 'BASE TABLE' order by table_name")
  for t in $tables; do sql="${sql}select '$t', count(*) from \`$t\` union all "; done
  _mysql_run tgt "${sql% union all }" > "$counts/target-tables-after.txt.part"
  mv "$counts/target-tables-after.txt.part" "$counts/target-tables-after.txt"
  "$here/../tools/table-counts.sh" diff "$counts/target-tables-before.txt" "$counts/target-tables-after.txt" || true
  echo "--- Object counts (tools/omrs_object_count.sql): source before, target before, target now; added = now - before, added-source = added - source before (0: all arrived, negative: fewer arrived) ---"
  _dim "[target SQL] tools/omrs_object_count.sql (read-only)"
  _mysql_run tgt "$(cat "$here/../tools/omrs_object_count.sql")" > "$counts/target-after.txt.part"
  mv "$counts/target-after.txt.part" "$counts/target-after.txt"
  awk -F' = ' 'FNR == 1 { file++ } { k = $1; gsub(/ +$/, "", k); if (!(k in seen)) { seen[k] = 1; order[++n] = k } v[file, k] = $2 }
    function num(x) { return x ~ /^ *-?[0-9]+ *$/ }
    END { printf "%-26s %12s %12s %12s %12s %12s\n", "", "source-before", "target-before", "target-now", "added", "added-source"
      for (i = 1; i <= n; i++) { k = order[i]; added = ""; diff = ""
        if (num(v[2, k]) && num(v[3, k])) { added = v[3, k] - v[2, k]; if (num(v[1, k])) diff = added - v[1, k] }
        printf "%-26s %12s %12s %12s %12s %12s\n", k, v[1, k], v[2, k], v[3, k], added, diff } }' \
    "$counts/source-before.txt" "$counts/target-before.txt" "$counts/target-after.txt"
  echo "--- Report files in $TARGET_SERVER_DIR/logs (data rows, header excluded) ---"
  suffix_csvs
  csv_row_counts
  health_center_counts
}

# Patient files by state: verifyPatients moves each file from exports/successful to exports/verified (no differences)
# or exports/failed_verification (differences); what is still in exports/successful is not verified yet.
# Prints: verified failed_verification left errors stage, where stage is the verifier running now (from the
# console log's end-of-verifier lines) and errors counts "Failed to verify or process patient" lines.
verify_state() {
  run_on tgt "n() { find $q_dir/exports/\$1 -maxdepth 1 -name '*_patient.json' 2>/dev/null | wc -l | tr -d ' '; }
    c() { k=\$(grep -c -e \"\$1\" $q_console 2>/dev/null); echo \"\${k:-0}\"; }
    if [ \"\$(c 'All patients processed for verification')\" = 0 ]; then st=verifyPatients
    elif [ \"\$(c 'All relationships processed for verification')\" = 0 ]; then st=verifyRelationships
    elif [ \"\$(c 'Users checked against')\" = 0 ]; then st=verifyUsers
    elif [ \"\$(c 'Complex obs check')\" = 0 ]; then st=verifyComplexObs
    else st='verifyUsers (earlier imports)'; fi
    echo \"\$(n verified) \$(n failed_verification) \$(n successful) \$(c 'Failed to verify or process patient') \$st\""
}

show_progress() {
  local v f left err stage
  read -r v f left err stage <<<"$(verify_state)"
  echo "--- Progress (patient files in $TARGET_SERVER_DIR/exports: verified, failed_verification, successful = not verified yet) ---"
  echo "running now: $stage"
  echo "patients verified, no differences: $v"
  echo "patients with differences: $f"
  echo "patients not verified yet: $left (of $((v + f + left)))"
  [ "${err:-0}" = 0 ] || echo "patients that could not be checked (errors in the console log): $err"
  echo "--- Last lines of the console log ---"
  run_on tgt "tail -n 3 $q_console 2>/dev/null; true"
}

# One line every 60 s while waiting.
progress19() {
  local v f left err stage
  read -r v f left err stage <<<"$(verify_state 2>/dev/null)" || return 0
  if [ "$stage" = verifyPatients ]; then
    echo "  ... verifyPatients: $((v + f)) of $((v + f + left)) patients checked ($v without differences, $f with differences$([ "${err:-0}" = 0 ] || echo ", $err errors")) after $1 s"
  else
    echo "  ... $stage (patients: $v without differences, $f with differences, $left not verified) after $1 s"
  fi
}

# Waits for the session to end, then runs this script again for the summary.
wait_for_verify() {
  wait_for_session tgt verify 60 progress19 || exit $?
  echo
  echo "The verification has ended. Running this script again for the summary:"
  exec "$here/19-verify.sh" "$settings_arg"
}

if tmux_running tgt verify; then
  echo "The verification is running (tmux session 'verify' on the target server; attach with: tmux attach -t verify)."
  show_progress
  echo
  echo "Nothing started. Waiting for it to end, with progress every 60 s (Ctrl-C is safe: the verification keeps running)."
  while_this_runs "nothing yet: 20-rebuild-index.sh can start as soon as the verifiers have ended (this script says when)"
  wait_for_verify
fi

refuse_while_running tgt "the verification needs the import to have ended (15-import-users-and-providers.sh / 17-import-patients-and-relationships.sh show progress)" import-users import-patients

restart_needed=0
if remote_test tgt "[ -f $q_done ]"; then
  echo "The verification has finished. Summary:"
  echo "(The verifiers have ended: you can start 20-rebuild-index.sh in another terminal now. This summary counts every"
  echo "table and object on the target, which takes a while.)"
  report
  echo
  echo "The verification is done: answer N to finish (next: step 20)."
  echo "Run it again only after changing something, e.g. patient files moved back to exports/successful or patients"
  echo "imported again. A new run checks only the patient files in exports/successful (\"not verified\" above): files"
  echo "already verified or with differences are not checked again. The relationship, user and complex obs verifiers"
  echo "run again in full."
  if ! ( confirm "start the verification again (the console log is moved aside)" ); then
    next_step "20-rebuild-index.sh" "the numbers above are what you expect: failed patients, table count changes, missing complex obs, report file rows"
    exit 0
  fi
  restart_needed=1
elif remote_test tgt "[ -s $q_console ]"; then
  echo "The session 'verify' is not running and the verification did not finish (no finished marker; the console log exists)."
  echo "Read the console log ($TARGET_SERVER_DIR/logs/verify-console.log) for the cause."
  confirm "start the verification again (the console log is moved aside)"
  restart_needed=1
fi
# verifyComplexObs reads the files 18 copies: no verification before 18 has finished (HAI-1327).
if ! marker_done copy-files; then
  echo "The data folders have not been copied yet: $WORKDIR/copy-files.done is missing (or was written for another target, site or mode)." >&2
  echo "Run 18-copy-files.sh to the end first (verifyComplexObs needs the files). Nothing started." >&2
  exit 1
fi
if [ "$restart_needed" = 1 ]; then
  tgt_work_write "rm -f $q_done && { [ ! -f $q_console ] || mv $q_console $q_logs/verify-console.\$(date +%Y%m%d-%H%M%S).log; }"
fi

# $(id -u) and $(id -g) expand on the server (tmux runs the command there). The server dir is mounted at the same path so the host paths in the importer .env exist in the container.
# $2: extra docker -e options (dotenv does not override variables that are already set).
node_cmd() { printf '%s' "$TARGET_DOCKER run --rm --user \"\$(id -u):\$(id -g)\" -e HOME=/tmp $2--network host -v $q_dir:$q_dir -w $q_dir/repo/src $NODE_IMAGE node $1.js"; }
chain="$(node_cmd verifyPatients ""); $(node_cmd verifyRelationships ""); $(node_cmd verifyUsers ""); $(node_cmd verifyComplexObs "")"
# Earlier imports into the same target (exportsdir|usermappings|facilityuuid): their users are verified with their own settings.
earlier=0
IFS=';' read -r -a entries <<<"${EARLIER_IMPORTS:-}"
for entry in "${entries[@]}"; do
  [ -n "${entry// /}" ] || continue
  IFS='|' read -r e_dir e_map e_fac <<<"$entry"
  if [ -z "$e_dir" ] || [ -z "$e_map" ] || [ -z "$e_fac" ]; then
    echo "EARLIER_IMPORTS entry '$entry' must be exportsdir|usermappings|facilityuuid" >&2; exit 2
  fi
  envs="-e TARGET_DIR=$(printf '%q' "$e_dir") -e EXPORT_USER_MAPPINGS_FILE=$(printf '%q' "$e_map") -e OPENMRS_SOURCE_FACILITY_UUID=$(printf '%q' "$e_fac") "
  chain="$chain; $(node_cmd verifyUsers "$envs")"
  earlier=$((earlier + 1))
done
echo "Verifiers: verifyPatients, verifyRelationships, verifyUsers, verifyComplexObs; verifyUsers again for $earlier earlier import(s)."
start_in_tmux tgt verify work "mkdir -p $q_logs && rm -f $q_done && { $chain; touch $q_done; } 2>&1 | tee -a $q_console"

while_this_runs "nothing yet: 20-rebuild-index.sh can start as soon as the verifiers have ended (this script says when)"
echo "Started. It takes a long time; this script waits, with progress every 60 s. Ctrl-C is safe, and so is a lost connection"
echo "or the laptop sleeping: the verification keeps running in tmux on the target. Run this script again to see progress."
wait_for_verify

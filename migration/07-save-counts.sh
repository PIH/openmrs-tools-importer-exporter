#!/usr/bin/env bash
# Step 07: save the "before" counts for the verification (18): object counts of the source and target databases
# (tools/omrs_object_count.sql) and per-table row counts of the target, in $WORKDIR/counts/. Read-only; counts only.
#   07-save-counts.sh [settings-file]
# Run it once both servers are locked (after 04 and 05), so the counts hold until the import: it can run while 06
# backs up the target (HAI-1327; it took about 20 minutes on ZL Central). Existing files are kept: delete them to save
# new counts. 14 does not start the import without them.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 07 "save the counts before the import"
require_settings SOURCE_MYSQL_CONTAINER SOURCE_DB TARGET_MYSQL_CONTAINER TARGET_DB

refuse_while_running tgt "the counts must be taken before the import" import-users import-patients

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
  run_with_progress "source object counts" _mysql_run src "$count_sql" > "$counts/source-before.txt.part"
  mv "$counts/source-before.txt.part" "$counts/source-before.txt"
fi
if [ -f "$counts/target-before.txt" ]; then
  echo "Keeping the existing $counts/target-before.txt (delete it to save new counts)"
else
  echo "Saving object counts of the target database (tools/omrs_object_count.sql)"
  _dim "[target SQL] tools/omrs_object_count.sql (read-only)"
  run_with_progress "target object counts" _mysql_run tgt "$count_sql" > "$counts/target-before.txt.part"
  mv "$counts/target-before.txt.part" "$counts/target-before.txt"
fi
if [ -f "$counts/target-tables-before.txt" ]; then
  echo "Keeping the existing $counts/target-tables-before.txt (delete it to save new counts)"
else
  echo "Saving per-table row counts of the target database (same format as tools/table-counts.sh)"
  tsql=$(table_sql "$TARGET_DB")
  _dim "[target SQL] select '<table>', count(*) from <table> union all ... (one per table)"
  run_with_progress "target table counts" _mysql_run tgt "$tsql" > "$counts/target-tables-before.txt.part"
  mv "$counts/target-tables-before.txt.part" "$counts/target-tables-before.txt"
fi
echo "Counts in $counts: $(wc -l < "$counts/source-before.txt" | tr -d ' ') source, $(wc -l < "$counts/target-before.txt" | tr -d ' ') target, $(wc -l < "$counts/target-tables-before.txt" | tr -d ' ') target tables"

next_step "08-build-user-mappings.sh" "the three counts files are there"

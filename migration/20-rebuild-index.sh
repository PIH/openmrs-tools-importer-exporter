#!/usr/bin/env bash
# Step 20: switch search indexing back on and rebuild the search index on the target (HAI-1309).
#   20-rebuild-index.sh [settings-file]
# Refuses (nothing changed) while tmux session import-users, import-patients or verify runs on the target, and unless
# 17 and 19 have finished (logs/import-patients.done and logs/verify.done in TARGET_SERVER_DIR).
# 0. copies the dossier number sequence from the source (before the restart: HAI-1327, HAI-1248),
# 1. removes hibernate.search.indexing.listeners.enabled=false (added by step 06) from TARGET_RUNTIME_PROPERTIES,
# 2. restarts the target and waits until it answers,
# 3. asks for the migrating user's OpenMRS password and rebuilds the index with a synchronous POST
#    searchindexupdate (returns when done; the password goes to curl on stdin, never into a command line).
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 20 "rebuild the search index"
require_settings TARGET_RUNTIME_PROPERTIES TARGET_RESTART_CMD TARGET_WAIT_URL TARGET_OPENMRS_URL MIGRATING_USERNAME \
  TARGET_MYSQL_CONTAINER TARGET_DB TARGET_SERVER_DIR SOURCE_MYSQL_CONTAINER SOURCE_DB DOSSIER_PREFIX

# The restart would cut a running import or verification short, and indexing must stay off until both have ended.
refuse_while_running tgt "the target must not be restarted and re-indexed during the import or the verification" import-users import-patients verify
for marker in import-patients.done verify.done; do
  if ! remote_test tgt "[ -f $(printf '%q' "$TARGET_SERVER_DIR/logs/$marker") ]"; then
    echo "$TARGET_SERVER_DIR/logs/$marker is missing on the target: run 17-import-patients-and-relationships.sh and 19-verify.sh to the end first (each writes its marker when it has finished). Nothing changed." >&2
    exit 1
  fi
done

# 0. Dossier number sequence: the target continues where the source stopped. Copied here (HAI-1327: no longer in the
# old 08, so the export does not wait for it) and before the restart below: pihcore turns automatic generation on at
# startup only once the generator is seeded (HAI-1248). The source has been locked since 03 and 04.
echo "--- Part 0: dossier number sequence (prefix $DOSSIER_PREFIX)"
qp=$(sql_quote "$DOSSIER_PREFIX")
seq_sql="select next_sequence_value from idgen_seq_id_gen where prefix=$qp"
src_seq=$(src_sql "$seq_sql" | head -n 1)
tgt_seq=$(tgt_sql "$seq_sql" | head -n 1)
for side in source target; do
  v=$src_seq; [ "$side" = target ] && v=$tgt_seq
  if [ -z "$v" ]; then
    echo "No idgen_seq_id_gen row with prefix '$DOSSIER_PREFIX' on the $side database; check DOSSIER_PREFIX and the dossier identifier source." >&2
    exit 2
  fi
done
echo "next_sequence_value: source $src_seq, target $tgt_seq"
seq_written=0
if [ "$src_seq" -eq "$tgt_seq" ]; then
  echo "Sequence values are already equal, nothing to write."
else
  if [ "$src_seq" -lt "$tgt_seq" ]; then
    echo "WARNING: the source value ($src_seq) is LOWER than the target value ($tgt_seq). Setting the target to it can hand out dossier numbers that already exist."
    typed=$(ask "To go ahead anyway, type the source value ($src_seq) again:")
    if [ "$typed" != "$src_seq" ]; then echo "Value not matched, stopping." >&2; exit 1; fi
  fi
  tgt_sql_write "update idgen_seq_id_gen set next_sequence_value = $src_seq where prefix = $qp"
  tgt_seq=$(tgt_sql "$seq_sql" | head -n 1)
  if [ "$tgt_seq" != "$src_seq" ]; then
    echo "The target next_sequence_value is '$tgt_seq' after the update, not $src_seq." >&2
    exit 2
  fi
  echo "Target next_sequence_value is now $tgt_seq (same as the source)."
  seq_written=1
fi

sudo_prefix=${TARGET_FILE_SUDO:-}
q() { printf "'%s'" "$1"; }
file=$(q "$TARGET_RUNTIME_PROPERTIES")
prop=hibernate.search.indexing.listeners.enabled=false

# 1 + 2. Remove the property and restart (nothing to do if step 06's line is not there).
echo "--- Part 1: indexing property in $TARGET_RUNTIME_PROPERTIES"
rc=0; target_property_line "$prop" || rc=$?
if [ "$rc" = 2 ]; then
  echo "Could not read $TARGET_RUNTIME_PROPERTIES on the target (file missing or unreadable, or sudo/ssh failed); not touching the file and not restarting." >&2
  exit 2
fi
if [ "$rc" = 0 ]; then
  # GNU sed (the target is Linux); no .bak copy, the file holds passwords.
  tgt_cmd_write "$sudo_prefix sed -i '/^hibernate\\.search\\.indexing\\.listeners\\.enabled=false\$/d' $file"
  echo "--- Part 2: restart the target"
  tgt_cmd_write "$TARGET_RESTART_CMD"
elif [ "$seq_written" = 1 ]; then
  echo "$prop is not in the file, nothing to remove."
  echo "--- Part 2: restart the target (the dossier sequence changed: pihcore checks the generator at startup)"
  tgt_cmd_write "$TARGET_RESTART_CMD"
else
  echo "$prop is not in the file, nothing to remove and no restart needed."
fi
wait_for_target

# 3. Rebuild the index. async=false: the call returns when the rebuild is done (about 12 minutes on a ZL Central copy).
echo "--- Part 3: rebuild the search index as $MIGRATING_USERNAME (synchronous, up to ${WAIT_TIMEOUT_SECONDS}s)"
pw=$(ask_secret "OpenMRS password of $MIGRATING_USERNAME on the target (not shown):")
start=$SECONDS
rebuild="curl --fail -sS --max-time $WAIT_TIMEOUT_SECONDS --config - -X POST -H 'Content-Type: application/json' -H 'Accept: application/json' -d '{\"async\": false}' -o /dev/null -w 'HTTP result: %{http_code}\n' $(q "$TARGET_OPENMRS_URL/ws/rest/v1/searchindexupdate")"
# As tgt_cmd_write_stdin, with a "still running" line every minute while the server rebuilds.
_dim "[target cmd] $rebuild (credentials on stdin)"
confirm "run this command on the TARGET server"
run_with_progress "index rebuild" run_on tgt "$rebuild" < <(printf '%s\n' "$(curl_user_config "$MIGRATING_USERNAME" "$pw")")
unset pw
echo "The index is rebuilt (took $((SECONDS - start))s); puppet can run on the target again now."

next_step "21-open-target.sh" "that a patient search in the target UI finds a migrated patient"

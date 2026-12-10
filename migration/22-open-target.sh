#!/usr/bin/env bash
# Step 22: open the target again for its users (HAI-1309).
#   22-open-target.sh [settings-file]
# Refuses (nothing changed) while step 06's hibernate.search.indexing.listeners.enabled=false line is still in
# TARGET_RUNTIME_PROPERTIES (step 20 not done). Then asks one question per earlier step (anything but yes stops with
# nothing changed). Checks the dossier number sequence copied by 20 still matches the source (real mode: refuses
# otherwise) and the generator (HAI-1333). Then un-retires only the users retired by
# this migration: reason 'Temp - migrating data' (step 06) and 'Migrating from <SOURCE_NAME>' (copied from the source
# by step 15). Users retired for any other reason stay retired. Checks innodb_flush_log_at_trx_commit.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 22 "open the target"
require_settings SOURCE_MYSQL_CONTAINER SOURCE_DB TARGET_MYSQL_CONTAINER TARGET_DB SOURCE_NAME TARGET_RUNTIME_PROPERTIES DOSSIER_PREFIX \
  SOURCE_FACILITY_UUID

is_yes() { case "$1" in y|Y|yes|YES|Yes) return 0 ;; esac; return 1; }

# Indexing must be back on (step 20) before users get in: read the runtime properties (read-only).
prop=hibernate.search.indexing.listeners.enabled=false
rc=0; target_property_line "$prop" || rc=$?
case "$rc" in
  0) echo "$prop is still in $TARGET_RUNTIME_PROPERTIES on the target: search indexing is off. Run 20-rebuild-index.sh first. Nothing changed." >&2; exit 1 ;;
  2) echo "Could not read $TARGET_RUNTIME_PROPERTIES on the target (file missing or unreadable, or sudo/ssh failed). Nothing changed." >&2; exit 2 ;;
esac
echo "$prop is not in $TARGET_RUNTIME_PROPERTIES (ok, indexing is on)"

# Read-only check first: the operator sees the warning before answering anything.
flush=$(tgt_sql "select @@innodb_flush_log_at_trx_commit")
if [ "$flush" != 1 ]; then
  echo "!!! WARNING: innodb_flush_log_at_trx_commit is '$flush' on the target, not 1. Not changed by this script." >&2
  echo "!!! Set it back to 1 (durable commits) before the target goes live." >&2
else
  echo "innodb_flush_log_at_trx_commit = 1 (ok)"
fi

# The dossier number sequence copied by 20 must still match the source (read-only): if the source moved on, someone
# could still register patients there, and the target would hand out those numbers again.
echo "--- Dossier number sequence (prefix $DOSSIER_PREFIX)"
qp=$(sql_quote "$DOSSIER_PREFIX")
seq_sql="select next_sequence_value from idgen_seq_id_gen where prefix=$qp"
src_seq=$(src_sql "$seq_sql" | head -n 1)
tgt_seq=$(tgt_sql "$seq_sql" | head -n 1)
if [ -z "$tgt_seq" ]; then
  echo "No idgen_seq_id_gen row with prefix '$DOSSIER_PREFIX' on the target (see the generator check below)."
elif [ "$src_seq" != "$tgt_seq" ]; then
  echo "Dossier sequence differs: source next_sequence_value '$src_seq', target '$tgt_seq' (20 copies it)."
  if [ "$MIGRATION_MODE" = real ]; then
    echo "The source handed out dossier numbers after 20 copied the sequence, or 20 did not copy it. Find out who can still use the source (03, 04), then run 20 again. Nothing changed." >&2
    exit 2
  fi
  echo "WARNING (test mode, the source is not locked): continuing. In real mode this stops here."
else
  echo "Dossier sequence matches on both sides: $src_seq."
fi

# Dossier numbers for new patients at the source facility: the target's generator with DOSSIER_PREFIX must be seeded (20),
# have automatic generation on for the facility, and not hand out a number already in use. pihcore turns the
# option on at startup once the generator is seeded (HAI-1248), except where allowUnseededIdentifierGenerators is set
# (e.g. a local test server). The generator hands out the prefix and 6 digits, so only those numbers can clash
# (HAI-1333: hand-typed numbers of other lengths, e.g. HSN0058976, are different numbers). Read-only: only warns.
in_next() { # N: identifiers in use among the next N numbers the generator hands out
  printf '(select count(*) from patient_identifier i where i.identifier_type = o.identifier_type and i.voided = 0 and i.identifier regexp concat(%s, %s) and cast(substring(i.identifier, char_length(s.prefix) + 1) as unsigned) between s.next_sequence_value and s.next_sequence_value + %s)' \
    "'^'" "concat(s.prefix, '[0-9]{6}\$')" "$(( $1 - 1 ))"
}
echo "--- Dossier generator for the source facility"
dossier=$(tgt_sql "select o.id, o.automatic_generation_enabled, s.next_sequence_value, $(in_next 1000), $(in_next 10000) from idgen_auto_generation_option o join location l on l.location_id = o.location join idgen_seq_id_gen s on s.id = o.source where l.uuid = $(sql_quote "$SOURCE_FACILITY_UUID") and s.prefix = $qp")
read -r opt_id auto_on next_seq in_1000 in_10000 <<<"$dossier" || true
if [ -z "$opt_id" ]; then
  echo "!!! WARNING: no dossier generator with prefix '$DOSSIER_PREFIX' is set up for the source facility ($SOURCE_FACILITY_UUID) on the target." >&2
  echo "!!! New patients registered there get no dossier number. Not changed by this script." >&2
elif [ "$next_seq" -lt 0 ] 2>/dev/null; then
  echo "!!! WARNING: the '$DOSSIER_PREFIX' dossier generator on the target is not seeded (next_sequence_value $next_seq): run 20 again. Not changed by this script." >&2
elif [ "$auto_on" != 1 ]; then
  echo "!!! WARNING: automatic dossier generation is OFF for the source facility on the target (idgen_auto_generation_option id $opt_id):" >&2
  echo "!!! registering a patient there fails with 'Unable to generate dossier number'. pihcore turns it on at startup once the" >&2
  echo "!!! generator is seeded, unless the server allows unseeded generators (allowUnseededIdentifierGenerators, e.g. a local" >&2
  echo "!!! config). Turn it on: update idgen_auto_generation_option set automatic_generation_enabled = 1 where id = $opt_id;" >&2
  echo "!!! then restart the target. Not changed by this script." >&2
else
  echo "dossier numbers: '$DOSSIER_PREFIX' generator seeded (next $next_seq), automatic generation on for the source facility"
  if [ "${in_1000:-0}" -gt 0 ] || [ "${in_10000:-0}" -gt 0 ]; then
    echo "!!! WARNING: some of the next numbers the '$DOSSIER_PREFIX' generator hands out are already in use on the target" >&2
    echo "!!! (prefix and 6 digits): $in_1000 of the next 1,000, $in_10000 of the next 10,000. A new patient could get one of" >&2
    echo "!!! them (see HAI-1333). Not changed by this script." >&2
  else
    echo "dossier numbers: none of the next 10,000 numbers is in use (ok)"
  fi
fi

echo
echo "This step lets users log in to the TARGET (production in real mode). Everything else must be finished first:"
for q in "16 password hashes copied after the last 15 run" "17 import finished" "18 files copied" "19 verify output reviewed" "20 index rebuilt"; do echo "  - $q"; done
for q in "16: have the password hashes been copied after the last 15 run?" "17: has the patient import finished?" "18: have the files been copied?" "19: has the verify output been reviewed and accepted?" \
         "20: has the search index rebuild finished?"; do
  a=$(ask "$q [y/N]")
  is_yes "$a" || { echo "Not confirmed, stopping. Nothing was changed." >&2; exit 1; }
done

echo "Before users get in (do these by hand, right after if not yet done):"
echo "  - re-enable backups in cron on the target and run one backup [42]: sudo crontab -e (root's crontab), un-comment the"
echo "    mysql-backup and backup-az lines, then run sudo /usr/local/sbin/mysqlbackup.sh once"
echo "  - re-enable 2FA for the migrating user${MIGRATING_USERNAME:+ ($MIGRATING_USERNAME)} [43]"

unretire() { # reason expected_zero_note
  local reason=$1 note=$2 q n sql
  q=$(sql_quote "$reason")
  n=$(tgt_sql "select count(*) from users where retired = 1 and retire_reason = $q")
  echo "$n users retired with reason '$reason' on the target"
  if [ "$n" -gt 0 ]; then
    sql="update users set retired = 0, retire_reason = null, retired_by = null, date_retired = null where retired = 1 and retire_reason = $q"
    tgt_sql_write "$sql"
  else
    echo "Nothing to un-retire for this reason, no write.${note:+ $note}"
  fi
}
unretire "Temp - migrating data" ""
if [ "$MIGRATION_MODE" = test ]; then
  unretire "Migrating from $SOURCE_NAME" "(0 is expected in test mode: the source was never locked)"
else
  unretire "Migrating from $SOURCE_NAME" ""
fi

# Mapped users keep their target account's state, so a user active on the source whose target account is retired
# (09's fyi-retired-differs.csv: source 0, target 1) couldn't log in after the migration. HAI-1321 decided to un-retire
# them (16 gave them the source password). The accounts still retired are listed (uuid, username, retire reason) in a
# file on this machine, not on the screen, then un-retired after a confirmation. 24 puts the file in the archive.
echo "--- mapped users active on the source whose target account is retired"
fyi="$WORKDIR/mappings/fyi-retired-differs.csv"
if [ ! -f "$fyi" ]; then
  echo "$fyi is not there (written by 09): check by hand whether mapped users' target accounts are retired."
else
  uuids=$(awk -F, 'NR > 1 && $(NF-1) == 0 && $NF == 1 { print $3 }' "$fyi" | grep -E '^[0-9A-Fa-f-]{36}$' || true)
  if [ -z "$uuids" ]; then
    echo "None in $fyi."
  else
    in_list=$(printf '%s\n' "$uuids" | sed "s/.*/'&'/" | paste -sd, -)
    list="$WORKDIR/logs/mapped-users-retired-on-target-$SOURCE_NAME.csv"
    { echo "target_uuid,target_username,retire_reason"
      tgt_sql "select concat_ws(',', uuid, username, replace(ifnull(retire_reason, ''), ',', ' ')) from users where retired = 1 and uuid in ($in_list) order by username" 2>/dev/null
    } > "$list"
    n=$(( $(wc -l < "$list") - 1 ))
    echo "$n mapped user(s) are active on the source and still retired on the target; list (with usernames) in $list"
    if [ "$n" -gt 0 ]; then
      sql="update users set retired = 0, retire_reason = null, retired_by = null, date_retired = null where retired = 1 and uuid in ($in_list)"
      _dim "[target SQL] $sql"
      echo "HAI-1321: these are un-retired after the migration (16 gave them the source password)."
      a=$(ask "Un-retire these $n target account(s)? [y/N]")
      if is_yes "$a"; then
        _mysql_run tgt "$sql"
        echo "Un-retired $n target account(s)."
      else
        echo "Left retired, against HAI-1321: un-retire them by hand (account management) or run this step again."
      fi
    fi
  fi
fi

next_step "23-shutdown-source.sh" "that users can log in to the target again, flush is 1, a backup was run and 2FA is back on"

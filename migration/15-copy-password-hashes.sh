#!/usr/bin/env bash
# Step 15: copy password hashes of the imported users from the source to the target (HAI-1314).
#   15-copy-password-hashes.sh [settings-file]
# The importer gives imported users random passwords; this copies the real hash and salt. One target
# mysql session receives, through this machine, a temporary table with the source hashes (generated
# by a read-only source query) and one with the uuids of the users that existed on the target before
# the import (from step 14), then runs the update and prints only how many rows it changed.
# The hashes go straight from ssh source to ssh target: nothing is written to disk here and nothing
# is printed or logged (the work dir holds only uuids). Run it right after step 14, before anyone can log in.
# Also (HAI-1321): a source user mapped onto a target account that is retired on the target but active on the source
# (08's fyi-retired-differs.csv, source 0 / target 1) gets the source user's hash on that target account; 20 then
# un-retires it. Checked again here: the target account is still retired for its own reason (not 05's temporary
# lock) and the source user is active or retired only by 03's lock. Users active on both keep the target password.
# HAI-1334: the same accounts also get the source's secret question and answer (the answer is hashed with the salt, so
# it only works together with it), and authentication.secondaryType 'secret' when the source user uses the secret
# question as second factor and the target account has no second factor set. TOTP secrets are not copied: they are
# encrypted with each server's own key.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 15 "copy password hashes to the target"
if [ "${SKIP_HASH_COPY_IN_TEST:-}" = true ]; then skip_in_test_mode "SKIP_HASH_COPY_IN_TEST=true"; fi
require_settings SOURCE_MYSQL_CONTAINER SOURCE_DB TARGET_MYSQL_CONTAINER TARGET_DB SOURCE_NAME

before="$WORKDIR/target-users-before-import.txt"
if [ ! -f "$before" ]; then
  echo "$before not found: run 14-import-users-and-providers.sh first (it saves the users that existed before the import)." >&2
  exit 1
fi
header="# target=$TARGET_HOST db=$TARGET_DB source=$SOURCE_NAME"
if [ "$(head -n 1 "$before")" != "$header" ]; then
  echo "$before is missing its first line '$header' or belongs to another target or site (found: '$(head -n 1 "$before")'). Run 14-import-users-and-providers.sh for this target." >&2
  exit 2
fi
n_before=$(grep -c -v '^\(#\|$\)' "$before" || true)

# HAI-1321: source -> target uuid pairs of mapped users active on the source and retired on the target (uuids only).
fyi="$WORKDIR/mappings/fyi-retired-differs.csv"
mapped_pairs=""
if [ -f "$fyi" ]; then
  mapped_pairs=$(awk -F, 'NR > 1 && $(NF-1) == 0 && $NF == 1 && $1 ~ /^[0-9A-Fa-f-]+$/ && $3 ~ /^[0-9A-Fa-f-]+$/ { print $1 "," $3 }' "$fyi")
else
  echo "$fyi not found (written by 08): no mapped users retired on the target to give the source password."
fi
n_mapped=$(printf '%s' "$mapped_pairs" | grep -c . || true)
temp_reason='Temp - migrating data'; lock_reason="Migrating from $SOURCE_NAME"

# Source side: read-only query that prints the insert statements.
src_gen="select concat('insert into tmp_hashes values (', quote(u.uuid), ',', quote(u.password), ',', quote(u.salt), ',', u.retired, ',', quote(u.retire_reason), ',', quote(u.secret_question), ',', quote(u.secret_answer), ',', if(find_in_set('secret', replace(up.property_value, ' ', '')) > 0, 1, 0), ');') from users u left join user_property up on up.user_id = u.user_id and up.property = 'authentication.secondaryType' where u.password is not null"
_require_read_only_sql "$src_gen"

head_sql="create temporary table tmp_hashes(uuid char(38) character set utf8 collate utf8_general_ci primary key, password varchar(128) character set utf8 collate utf8_general_ci, salt varchar(128) character set utf8 collate utf8_general_ci, retired tinyint, retire_reason varchar(255) character set utf8 collate utf8_general_ci, secret_question varchar(255) character set utf8 collate utf8_general_ci, secret_answer varchar(255) character set utf8 collate utf8_general_ci, uses_secret tinyint);
create temporary table tmp_before(uuid char(38) character set utf8 collate utf8_general_ci primary key);
create temporary table tmp_mapped(src_uuid char(38) character set utf8 collate utf8_general_ci, tgt_uuid char(38) character set utf8 collate utf8_general_ci primary key);"
imp_where="where u.uuid not in (select uuid from tmp_before)"
map_where="where u.retired = 1 and binary ifnull(u.retire_reason, '') <> binary $(sql_quote "$temp_reason") and (h.retired = 0 or binary ifnull(h.retire_reason, '') = binary $(sql_quote "$lock_reason"))"
# Second factor 'secret' for those accounts, unless the target account already has a second factor (insert ignore).
prop_sql="insert ignore into user_property (user_id, property, property_value) select u.user_id, 'authentication.secondaryType', 'secret' from"
update_sql="update users u join tmp_hashes h on u.uuid = h.uuid set u.password = h.password, u.salt = h.salt, u.secret_question = h.secret_question, u.secret_answer = h.secret_answer $imp_where;
select row_count();
update users u join tmp_mapped m on u.uuid = m.tgt_uuid join tmp_hashes h on h.uuid = m.src_uuid set u.password = h.password, u.salt = h.salt, u.secret_question = h.secret_question, u.secret_answer = h.secret_answer $map_where;
select row_count();
$prop_sql users u join tmp_hashes h on u.uuid = h.uuid $imp_where and h.uses_secret = 1 and h.secret_question is not null;
select row_count();
$prop_sql users u join tmp_mapped m on u.uuid = m.tgt_uuid join tmp_hashes h on h.uuid = m.src_uuid $map_where and h.uses_secret = 1 and h.secret_question is not null;
select row_count();
select count(*) from users u join tmp_hashes h on u.uuid = h.uuid $imp_where and h.secret_question is not null;
select count(*) from users u join tmp_mapped m on u.uuid = m.tgt_uuid join tmp_hashes h on h.uuid = m.src_uuid $map_where and h.secret_question is not null;"

echo "Source query (read-only): $src_gen"
echo "Target session (one connection, temporary tables only, then the update):"
printf '%s\n' "$head_sql"
echo "<uuids from $before ($n_before), inserted into tmp_before>"
echo "<source/target uuid pairs from $fyi ($n_mapped, active on the source, retired on the target), inserted into tmp_mapped>"
echo "<hashes streamed from source>"
printf '%s\n' "$update_sql"
confirm "update users.password, users.salt, users.secret_question and users.secret_answer (and add authentication.secondaryType 'secret' where the source user uses the secret question as second factor) on the TARGET database for every imported user (not the $n_before users that existed before the import), and for the $n_mapped mapped target accounts retired on the target but active on the source (HAI-1321); hashes are streamed from the source and never shown or stored"

# Laptop-side filter between the servers: target password line (prompt auth), table definitions, the
# before-import uuids, the source inserts, then the update. Stores nothing.
_wrap_for_target() {
  mysql_pw_line tgt
  printf '%s\n' "$head_sql"
  awk '/^#/ || /^[[:space:]]*$/ { next } { gsub(/\\/, "\\\\"); gsub(/\047/, "\047\047"); print "insert into tmp_before values (\047" $0 "\047);" }' "$before"
  [ -z "$mapped_pairs" ] || printf '%s\n' "$mapped_pairs" | awk -F, '{ print "insert into tmp_mapped values (\047" $1 "\047,\047" $2 "\047);" }'
  cat
  printf '%s\n' "$update_sql"
}

flags='--raw --default-character-set=utf8'
# Errors from mysql may quote the statement that failed: hide anything in quotes.
result=$(pipe_src_to_tgt "$(mysql_cmd src "$flags")" "$(mysql_cmd tgt "$flags")" _wrap_for_target \
  < <(mysql_input src "$src_gen") 2> >(sed -E "s/'[^']*'/'<hidden>'/g" >&2))
read -r count count_mapped prop prop_mapped sq sq_mapped <<< "$(printf '%s\n' "$result" | tail -n 6 | tr '\n' ' ')"
case "$count$count_mapped$prop$prop_mapped$sq$sq_mapped" in ''|*[!0-9]*) echo "Unexpected result from the target (expected six counts)" >&2; exit 1 ;; esac
# MySQL counts only rows that change: a user who already has the source's hash (an earlier run of 15) isn't counted.
echo "Password hashes updated for $count imported users (users who already had the source's hash are not counted, so a re-run shows 0)"
echo "Password hashes updated for $count_mapped mapped users retired on the target but active on the source (HAI-1321; 20 un-retires them; same counting)"
echo "Secret questions (HAI-1334): $sq imported and $sq_mapped mapped accounts now have the source's secret question and answer;"
echo "  second factor 'secret' added for $prop imported and $prop_mapped mapped accounts (source uses it, target had no second factor)."
echo "  Two-factor apps (TOTP) are not copied: those users set it up again on the target."

next_step "16-import-patients-and-relationships.sh" "on the first run, the imported-users count above equals the number of users the import created (14 printed the users count); users that failed to import have no hash"

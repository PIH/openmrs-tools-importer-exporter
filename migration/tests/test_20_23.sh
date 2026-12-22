# Tests for 20-open-target.sh, 21-backup-source.sh, 22-shutdown-source.sh, 23-archive-and-clean.sh (7z is a stub on PATH).
_l22env() { cp tests/fixtures/test.env "$WORKDIR/l.env"; local kv; for kv in "$@"; do echo "$kv" >> "$WORKDIR/l.env"; done; }
# 20 reads TARGET_RUNTIME_PROPERTIES ($WORKDIR/openmrs-runtime.properties in test.env): without the indexing line by default.
_seed22() { printf 'a=b\n' > "$WORKDIR/openmrs-runtime.properties"; testdb.sh sql tgt_db "delete from users; delete from person"
  testdb.sh sql src_db "delete from idgen_seq_id_gen"; testdb.sh sql tgt_db "delete from idgen_auto_generation_option; delete from idgen_seq_id_gen"
  testdb.sh sql tgt_db "insert into person(person_id,date_created,uuid,creator) values(1,now(),'u1',1),(2,now(),'u2',1),(3,now(),'u3',1),(4,now(),'u4',1);
    insert into users(user_id,system_id,username,person_id,date_created,creator,uuid,retired,retire_reason,retired_by,date_retired) values
    (11,'a','alice',1,now(),1,'x1',1,'Temp - migrating data',11,now()),
    (12,'b','bob',2,now(),1,'x2',1,'Migrating from TestSource',11,now()),
    (13,'c','carol',3,now(),1,'x3',1,'Left the clinic',11,now()),
    (14,'d','dave',4,now(),1,'x4',0,null,null,null)"; }
_stub7z() { mkdir -p "$WORKDIR/stub"
  cat > "$WORKDIR/stub/7z" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$WORKDIR/7z.argv"; pwd > "$WORKDIR/7z.pwd"
for a; do case "$a" in *.7z) echo archive > "$a" ;; esac; done
exit 0
STUB
  chmod +x "$WORKDIR/stub/7z"; rm -f "$WORKDIR/7z.argv"; export PATH="$WORKDIR/stub:$PATH"; }
_retired22() { testdb.sh sql tgt_db "select group_concat(username order by username) from users where retired=1"; }

test_open_target_refuses_on_no() { _seed22; _l22env
  for ans in 'y\ny\ny\ny\nn\n' 'n\n' 'y\nmaybe\ny\ny\ny\n'; do
    out=$(printf "$ans" | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
    assert_eq "alice,bob,carol" "$(_retired22)"
  done
}
test_open_target_unretires_both_reasons_only() { _seed22; _l22env MIGRATION_MODE=real
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_eq "carol" "$(_retired22)"
  assert_eq "Left the clinic" "$(testdb.sh sql tgt_db "select retire_reason from users where username='carol'")"
  assert_eq "NULL|NULL|NULL" "$(testdb.sh sql tgt_db "select concat(ifnull(retire_reason,'NULL'),'|',ifnull(retired_by,'NULL'),'|',ifnull(date_retired,'NULL')) from users where username='alice'")"
  assert_contains "$out" "1 users retired with reason 'Temp - migrating data'"
  assert_contains "$out" "[43]"; assert_contains "$out" "[42]"; assert_contains "$out" "mysqlbackup.sh once"; assert_contains "$out" "Next: 21-backup-source.sh"
}
test_open_target_zero_rows_skips_write() { _seed22; testdb.sh sql tgt_db "update users set retired=0 where retire_reason like 'Temp%' or retire_reason like 'Migrating%'"; _l22env
  out=$(printf 'y\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "0 users retired"; assert_not_contains "$out" "Proceed?"
  assert_contains "$out" "0 is expected in test mode"
}
test_open_target_warns_when_flush_not_1() { _seed22; _l22env
  testdb.sh sql tgt_db "set global innodb_flush_log_at_trx_commit=2"
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); rc=$?
  testdb.sh sql tgt_db "set global innodb_flush_log_at_trx_commit=1"
  assert_eq 0 $rc "$out"; assert_contains "$out" "WARNING"; assert_contains "$out" "'2'"
}
test_backup_source_skipped_in_test_mode() { rm -f "$WORKDIR/src.backup"; _l22env
  out=$(printf 'y\ny\n' | ./21-backup-source.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "skipped in test mode"; [ ! -e "$WORKDIR/src.backup" ] || { echo "backup ran"; exit 1; }
}
test_backup_source_waits_for_file_copy() { rm -f "$WORKDIR/src.backup" "$WORKDIR/copy-files.done"; _l22env MIGRATION_MODE=real
  out=$(printf 'y\ny\n' | ./21-backup-source.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "Run 17-copy-files.sh to the end first"; [ ! -e "$WORKDIR/src.backup" ] || { echo "backup ran"; exit 1; }
}
test_backup_source_refuses_percona_only() { rm -f "$WORKDIR/src.backup"; MIGRATION_MODE=real write_marker copy-files
  _l22env MIGRATION_MODE=real "SOURCE_BACKUP_CMDS='echo b1 --percona-only >> \$WORKDIR/src.backup'"
  out=$(printf 'y\n' | ./21-backup-source.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "full backup"; [ ! -e "$WORKDIR/src.backup" ] || { echo "backup ran"; exit 1; }
}
test_backup_source_runs_each_command_confirmed() { rm -f "$WORKDIR/src.backup" "$WORKDIR/backup-source.done"; MIGRATION_MODE=real write_marker copy-files
  _l22env MIGRATION_MODE=real
  out=$(printf 'y\ny\n' | ./21-backup-source.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_eq "b1 b2" "$(tr '\n' ' ' < "$WORKDIR/src.backup" | sed 's/ $//')"
  assert_eq 2 "$(printf '%s' "$out" | grep -c 'Proceed?')"; assert_contains "$out" "Next: 22-shutdown-source.sh"
  MIGRATION_MODE=real marker_done backup-source || { echo "no marker: $(cat "$WORKDIR/backup-source.done" 2>&1)"; exit 1; }
}
test_backup_source_declined_writes_no_marker() { rm -f "$WORKDIR/src.backup"; MIGRATION_MODE=real write_marker copy-files
  MIGRATION_MODE=real write_marker backup-source; _l22env MIGRATION_MODE=real
  out=$(printf 'y\nn\n' | ./21-backup-source.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  [ ! -e "$WORKDIR/backup-source.done" ] || { echo "marker left from an earlier run"; exit 1; }
}
test_shutdown_refuses_without_source_backup() { mkdir -p "$WORKDIR/stub" "$WORKDIR/compose"; rm -f "$WORKDIR/backup-source.done" "$WORKDIR/dk.argv"
  printf '#!/usr/bin/env bash\necho "$*" >> "$WORKDIR/dk.argv"\n' > "$WORKDIR/stub/mydocker"; chmod +x "$WORKDIR/stub/mydocker"
  _l22env MIGRATION_MODE=real SOURCE_COMPOSE_DIR="$WORKDIR/compose" "SOURCE_DOCKER=$WORKDIR/stub/mydocker"
  out=$(printf 'y\n' | ./22-shutdown-source.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "Run 21-backup-source.sh to the end first"; [ ! -e "$WORKDIR/dk.argv" ] || { echo "compose ran"; exit 1; }
}
test_shutdown_skipped_in_test_mode() { _l22env SOURCE_COMPOSE_DIR="$WORKDIR"
  out=$(printf 'y\n' | ./22-shutdown-source.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "skipped in test mode"; assert_not_contains "$out" "Proceed?"; assert_not_contains "$out" "PETL"
}
test_shutdown_runs_compose_down_with_setting() { mkdir -p "$WORKDIR/stub" "$WORKDIR/compose"; MIGRATION_MODE=real write_marker backup-source
  printf '#!/usr/bin/env bash\necho "$*" >> "$WORKDIR/dk.argv"\n' > "$WORKDIR/stub/mydocker"; chmod +x "$WORKDIR/stub/mydocker"; rm -f "$WORKDIR/dk.argv"
  _l22env MIGRATION_MODE=real SOURCE_COMPOSE_DIR="$WORKDIR/compose" "SOURCE_DOCKER=$WORKDIR/stub/mydocker"
  out=$(printf 'y\n' | ./22-shutdown-source.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_eq "compose down" "$(cat "$WORKDIR/dk.argv")"; assert_contains "$out" "[41]"; assert_contains "$out" "backup-az"; assert_contains "$out" "Next: 23-archive-and-clean.sh"
  assert_contains "$out" "remove TestSource from PETL and do a zl-etl release"; assert_contains "$out" "HAI-1337"
  assert_contains "$out" "remove TestSource's datasource"; assert_contains "$out" "remove_old_server_data.sql"
  assert_contains "$out" "only after the target's backup from 20"; assert_contains "$out" "no TestSource server"
  assert_contains "$out" "Percona restore directory"
}

# 23 with separate server dirs: S = source ($WORKDIR/srv24), T = target ($WORKDIR/tsrv24); the laptop keeps $WORKDIR.
_seed24() { _stub7z; S="$WORKDIR/srv24"; T="$WORKDIR/tsrv24"
  rm -rf "$S" "$T" "$WORKDIR/lists" "$WORKDIR/mappings"
  mkdir -p "$S/exports" "$S/logs" "$S/lists" "$S/repo/src" "$T/exports/successful" "$T/logs" "$T/mappings" "$T/repo/src" "$T/patients-failed-pass1" "$WORKDIR/lists" "$WORKDIR/mappings"
  : > "$S/repo/src/.env"; : > "$S/files-a.zip"; : > "$S/exports/p_patient.json"; : > "$S/lists/x.csv"; echo review > "$S/logs/source-data-review-TestSource.csv"; printf 'h\n1\n' > "$S/logs/encounters-outside-visit-TestSource.csv"
  : > "$T/repo/src/.env"; : > "$T/files-a.zip"; : > "$T/exports/successful/p_patient.json"; : > "$T/mappings/user_mappings.csv"
  : > "$T/logs/invalid-identifiers-TestSource.csv"; : > "$T/logs/app.log"
  : > "$WORKDIR/lists/x.csv"; : > "$WORKDIR/mappings/user_mappings.csv"; }
_l24env() { _l22env "SOURCE_SERVER_DIR=$WORKDIR/srv24" "TARGET_SERVER_DIR=$WORKDIR/tsrv24" "$@"; }
_run24() { out=$(printf "$1" | ./23-archive-and-clean.sh "$WORKDIR/l.env" 2>&1); rc=$?; }

test_clean_asks_about_site_reports_before_archive() { _seed24; _l24env
  printf 'h\n1\n2\n' > "$T/logs/visits-before-birthdate-TestSource.csv"
  local R="$WORKDIR/reports-for-site"; rm -rf "$R"
  _run24 'y\nn\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "$R/invalid-identifiers-TestSource.csv: 0 rows (from $T/logs/invalid-identifiers-TestSource.csv)"
  assert_contains "$out" "$R/visits-before-birthdate-TestSource.csv: 2 rows (from $T/logs/visits-before-birthdate-TestSource.csv)"
  assert_contains "$out" "$R/source-data-review-TestSource.csv: 0 rows"
  assert_contains "$out" "$T/source-logs/source-data-fixes*.csv: none"
  assert_contains "$out" "$R/encounters-outside-visit-TestSource.csv: 1 rows"
  # HAI-1327: the reports are copied to the laptop
  assert_eq "$(printf 'h\n1\n2')" "$(cat "$R/visits-before-birthdate-TestSource.csv")"; assert_eq review "$(cat "$R/source-data-review-TestSource.csv")"
  [ ! -e "$R/source-data-fixes*.csv" ] || { echo "copied a missing report"; exit 1; }
  assert_contains "$out" "team on the ground"; assert_not_contains "$out" "Jira"
  [ -d "$T/exports" ] && [ -f "$T/logs/invalid-identifiers-TestSource.csv" ] || { echo "changed"; exit 1; }
  [ ! -e "$WORKDIR/7z.argv" ] || { echo "7z ran"; exit 1; }
}
# Over ssh every report is copied, not only the first: ssh reads stdin like the real one (the stub drains it), which
# in the copy loop is the rest of the report list. A local target (bash -c) never showed this (SSPE, 2026-12-21).
test_clean_copies_every_report_over_ssh() { _seed24
  printf '#!/usr/bin/env bash\nwhile [ $# -gt 0 ]; do case "$1" in -o) shift 2 ;; -t|-n) shift ;; *) break ;; esac; done\nshift\nin=$(mktemp); cat > "$in"; bash -c "$*" < "$in"; rc=$?; rm -f "$in"; exit $rc\n' > "$WORKDIR/stub/ssh"
  chmod +x "$WORKDIR/stub/ssh"; _l24env SOURCE_HOST=fake-source TARGET_HOST=fake-target
  printf 'h\n1\n2\n' > "$T/logs/visits-before-birthdate-TestSource.csv"; printf 'h\n1\n' > "$S/logs/source-data-fixes-TestSource.csv"
  local R="$WORKDIR/reports-for-site"; rm -rf "$R"
  # The answers come on fd 3, not stdin: the ssh stub drains stdin, as real ssh does.
  out=$(MIGRATION_CONFIRM_INPUT=/dev/fd/3 ./23-archive-and-clean.sh "$WORKDIR/l.env" </dev/null 3< <(printf 'y\nn\n') 2>&1); rc=$?
  rm -f "$WORKDIR/stub/ssh"; assert_eq 1 $rc "$out"
  assert_contains "$out" "$R/invalid-identifiers-TestSource.csv: 0 rows"
  assert_contains "$out" "$R/visits-before-birthdate-TestSource.csv: 2 rows"
  assert_contains "$out" "$R/source-data-fixes-TestSource.csv: 1 rows"
  assert_contains "$out" "$R/source-data-review-TestSource.csv: 0 rows"
  assert_contains "$out" "$R/encounters-outside-visit-TestSource.csv: 1 rows"
  assert_eq "$(printf 'h\n1\n2')" "$(cat "$R/visits-before-birthdate-TestSource.csv")"
  assert_eq "$(printf 'h\n1')" "$(cat "$R/source-data-fixes-TestSource.csv")"; assert_eq review "$(cat "$R/source-data-review-TestSource.csv")"
}
test_clean_archive_holds_exports_logs_source_logs_mappings() { _seed24; _l24env
  _run24 'y\ny\ny\nn\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "tar c -C $S/logs ."; assert_contains "$out" "tar x -C $T/source-logs"
  assert_eq review "$(cat "$T/source-logs/source-data-review-TestSource.csv")"
  assert_contains "$out" "7z a -p -mhe=on"; assert_contains "$out" "$T/TestSource-exports-"
  assert_contains "$(cat "$WORKDIR/7z.argv")" ".7z exports logs source-logs mappings"
  assert_eq "$T" "$(cat "$WORKDIR/7z.pwd")"
  assert_contains "$out" "[46.2-46.3]"
  # HAI-1327: a copy of the archive on the laptop, sizes compared
  ls "$WORKDIR"/archive/TestSource-exports-*.7z >/dev/null || { echo "no laptop copy"; exit 1; }
  assert_eq archive "$(cat "$WORKDIR"/archive/TestSource-exports-*.7z)"; assert_contains "$out" "same as on the target"
  [ -d "$T/exports" ] && [ -f "$T/files-a.zip" ] && [ -d "$S/logs" ] || { echo "deleted before backup confirmed"; exit 1; }
  ls "$T"/TestSource-exports-*.7z >/dev/null
}
test_clean_source_logs_copy_declined_stops() { _seed24; _l24env
  _run24 'n\n'; assert_eq 1 $rc "$out"; assert_not_contains "$out" "team on the ground"
  [ ! -e "$WORKDIR/7z.argv" ] && [ -d "$S/logs" ] || { echo "went on"; exit 1; }
}
test_clean_stops_when_source_unreachable() { _seed24; _l24env SOURCE_HOST=no-such-host.invalid
  _run24 'y\ny\ny\ny\ny\ny\ny\n'; assert_eq 2 $rc "$out"
  assert_contains "$out" "Could not check on the src server"; assert_not_contains "$out" "nothing to copy"
  [ -d "$T/exports" ] && [ ! -e "$WORKDIR/7z.argv" ] || { echo "went on"; exit 1; }
}
test_clean_archives_the_retired_mapped_users_list() { _seed24; _l24env
  printf 'target_uuid,target_username,retire_reason\nu1,erin,old\n' > "$WORKDIR/logs/mapped-users-retired-on-target-TestSource.csv"
  _run24 'y\ny\ny\ny\nn\n'; assert_eq 1 $rc "$out"
  assert_eq "$(printf 'target_uuid,target_username,retire_reason\nu1,erin,old')" "$(cat "$T/logs/mapped-users-retired-on-target-TestSource.csv")"
  assert_contains "$(cat "$WORKDIR/7z.argv")" ".7z exports logs source-logs mappings"
  rm -f "$WORKDIR/logs/mapped-users-retired-on-target-TestSource.csv"
}
test_clean_without_source_logs_archives_the_rest() { _seed24; _l24env; rm -rf "$S/logs"
  _run24 'y\ny\nn\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "no logs folder on the source"
  assert_contains "$(cat "$WORKDIR/7z.argv")" ".7z exports logs mappings"
}
test_clean_deletes_confirmed_things_keeps_archive() { _seed24; _l24env
  _run24 'y\ny\ny\ny\ny\ny\ny\n'; assert_eq 0 $rc "$out"
  for p in "$T/exports" "$T/logs" "$T/source-logs" "$T/mappings" "$T/repo/src/.env" "$T/files-a.zip" "$T/patients-failed-pass1" \
           "$S/exports" "$S/logs" "$S/lists" "$S/repo/src/.env" "$S/files-a.zip" "$WORKDIR/lists" "$WORKDIR/mappings"; do
    [ ! -e "$p" ] || { echo "$p still there"; exit 1; }
  done
  [ -d "$T/repo" ] && [ -d "$S/repo" ] || { echo "repo removed"; exit 1; }
  ls "$T"/TestSource-exports-*.7z >/dev/null
  assert_contains "$(cat "$WORKDIR/7z.argv")" "-p -mhe=on"; assert_contains "$out" "Migration steps complete."
  assert_contains "$out" "Left on this laptop:"; assert_contains "$out" "The logs contain patient identifiers and usernames - delete them or keep them protected."
  assert_not_contains "$out" "Next:"
}
test_clean_declined_deletion_keeps_files() { _seed24; _l24env
  _run24 'y\ny\ny\ny\nn\n'; assert_eq 1 $rc "$out"
  [ -d "$T/exports" ] && [ -d "$T/logs" ] && [ -d "$S/logs" ] || { echo "deleted although declined"; exit 1; }
}
test_clean_refuses_root_server_dir() { _seed24
  for kv in SOURCE_SERVER_DIR=/ TARGET_SERVER_DIR=/ SOURCE_SERVER_DIR=; do
    _l24env "$kv"
    _run24 'y\ny\ny\ny\ny\ny\ny\n'
    [ "$rc" -ne 0 ] || { echo "no refusal for $kv"; exit 1; }
    [ -d "$T/exports" ] && [ -d "$S/exports" ] || { echo "deleted for $kv"; exit 1; }
  done
}
test_clean_refuses_when_archive_exists() { _seed24; _l24env
  : > "$T/TestSource-exports-$(date +%Y%m%d).7z"
  _run24 'y\ny\ny\ny\ny\ny\ny\n'; assert_eq 2 $rc "$out"
  assert_contains "$out" "already exists"; [ -d "$T/exports" ] && [ ! -e "$WORKDIR/7z.argv" ] && [ ! -e "$T/source-logs" ] || exit 1
}

test_open_target_lists_and_offers_to_unretire_mapped_users() {
  local U1=11111111-1111-1111-1111-111111111111 U2=22222222-2222-2222-2222-222222222222 U3=33333333-3333-3333-3333-333333333333
  _seed22; _l22env
  testdb.sh sql tgt_db "insert into person(person_id,date_created,uuid,creator) values(5,now(),'u5',1),(6,now(),'u6',1);
    insert into users(user_id,system_id,username,person_id,date_created,creator,uuid,retired,retire_reason,retired_by,date_retired) values
    (15,'e','erin',5,now(),1,'$U1',1,'bulk retired after system migration',11,now()),
    (16,'f','frank',6,now(),1,'$U2',1,'retired during account management',11,now())"
  mkdir -p "$WORKDIR/mappings"
  printf 'source_uuid,source_username,target_uuid,target_username,source_retired_ignoring_migration_lock,target_retired_ignoring_temp_lock\ns1,erin,%s,erin,0,1\ns2,frank,%s,frank,0,1\ns3,x,%s,x,1,0\n' "$U1" "$U2" "$U3" > "$WORKDIR/mappings/fyi-retired-differs.csv"
  # declined: list written, accounts stay retired, the step still finishes
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "2 mapped user(s) are active on the source and still retired on the target"
  assert_not_contains "$out" "erin"; assert_contains "$out" "HAI-1321: these are un-retired"; assert_contains "$out" "Left retired"; assert_contains "$out" "Next: 21-backup-source.sh"
  list="$WORKDIR/logs/mapped-users-retired-on-target-TestSource.csv"
  assert_eq 3 "$(wc -l < "$list" | tr -d ' ')"; assert_contains "$(cat "$list")" "$U1,erin,bulk retired after system migration"
  assert_eq 2 "$(testdb.sh sql tgt_db "select count(*) from users where retired=1 and user_id in (15,16)")"
  # accepted: both un-retired, nobody else
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "Un-retired 2 target account(s)."
  assert_eq 0 "$(testdb.sh sql tgt_db "select count(*) from users where retired=1 and user_id in (15,16)")"
  assert_eq "carol" "$(_retired22)"
  # nothing left: no question
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "0 mapped user(s) are active on the source and still retired"; assert_not_contains "$out" "Un-retire these"
  rm -f "$WORKDIR/mappings/fyi-retired-differs.csv"
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "fyi-retired-differs.csv is not there"
  rm -f "$WORKDIR/logs/mapped-users-retired-on-target-TestSource.csv"
}
# Dossier generator for the source facility (test.env: DOSSIER_PREFIX=TST, SOURCE_FACILITY_UUID=1111...).
_dossier22() { local seq=$1 auto=$2; shift 2
  testdb.sh sql tgt_db "delete from idgen_auto_generation_option; delete from idgen_seq_id_gen; delete from patient_identifier;
    insert ignore into location(name,date_created,uuid) values('Facility',now(),'11111111-1111-1111-1111-111111111111');
    insert into idgen_seq_id_gen(id,next_sequence_value,base_character_set,first_identifier_base,prefix) values(1,$seq,'0123456789','0','TST');
    insert into idgen_auto_generation_option(identifier_type,source,automatic_generation_enabled,location,uuid)
      select 4,1,$auto,location_id,'opt1' from location where uuid = '11111111-1111-1111-1111-111111111111'"
  local n; for n in "$@"; do testdb.sh sql tgt_db "insert into patient_identifier(patient_id,identifier,identifier_type,uuid) values(1,'$n',4,uuid())"; done
}
test_open_target_checks_dossier_generator() { _seed22; _l22env
  _dossier22 100 1 TST000099 TST000005
  out=$(printf 'y\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "dossier numbers: 'TST' generator seeded (next 100), automatic generation on"
  _dossier22 100 0
  out=$(printf 'y\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "automatic dossier generation is OFF"; assert_contains "$out" "where id = "
  _dossier22 -1 0
  out=$(printf 'y\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "is not seeded (next_sequence_value -1)"
  # HAI-1333: only the prefix and 6 digits can clash; other lengths and numbers below the next value don't count
  _dossier22 100 1 TST000100 TST000250 TST005000 TST0000150 TST00150 TST000099
  out=$(printf 'y\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "2 of the next 1,000, 3 of the next 10,000"
  _dossier22 100 1 TST0000150 TST00150 TST020000
  out=$(printf 'y\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "none of the next 10,000 numbers is in use (ok)"
  testdb.sh sql tgt_db "delete from idgen_auto_generation_option"
  out=$(printf 'y\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "no dossier generator with prefix 'TST'"
  testdb.sh sql tgt_db "delete from idgen_seq_id_gen; delete from patient_identifier"
}
# HAI-1327: the sequence copied by 19 must still match the source; real mode stops, test mode warns.
test_open_target_checks_dossier_sequence_matches_source() { _seed22; _l22env MIGRATION_MODE=real
  _dossier22 100 1
  testdb.sh sql src_db "insert into idgen_seq_id_gen(id,next_sequence_value,base_character_set,first_identifier_base,prefix) values(1,103,'0123456789','0','TST')"
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 2 $? "$out"
  assert_contains "$out" "source next_sequence_value '103', target '100'"; assert_not_contains "$out" "Proceed?"
  assert_eq "alice,bob,carol" "$(_retired22)"
  _l22env
  out=$(printf 'y\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "WARNING (test mode"
  testdb.sh sql src_db "update idgen_seq_id_gen set next_sequence_value = 100"
  out=$(printf 'y\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "Dossier sequence matches on both sides: 100."
  testdb.sh sql src_db "delete from idgen_seq_id_gen"; testdb.sh sql tgt_db "delete from idgen_auto_generation_option; delete from idgen_seq_id_gen; delete from patient_identifier"
}
test_open_target_banner_and_items() { _seed22; _l22env
  out=$(printf 'y\ny\nn\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "lets users log in to the TARGET (production in real mode)"
  for w in "15 password hashes copied after the last 14 run" "16 import finished" "17 files copied" "18 verify output reviewed" "19 index rebuilt"; do assert_contains "$out" "$w"; done
  assert_not_contains "$out" "spot checks"
  assert_eq "alice,bob,carol" "$(_retired22)"
}
test_open_target_flush_warning_before_confirm() { _seed22; _l22env
  testdb.sh sql tgt_db "set global innodb_flush_log_at_trx_commit=2"
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1)
  testdb.sh sql tgt_db "set global innodb_flush_log_at_trx_commit=1"
  w=${out%%WARNING*}; c=${out%%Proceed?*}
  [ ${#w} -lt ${#c} ] || { echo "warning not before first confirm"; exit 1; }
  r=${out%%\[43\]*}; [ ${#r} -lt ${#c} ] || { echo "reminders not before confirm"; exit 1; }
}
# I4: the 15 question, and no opening while 05's indexing line is still in the runtime properties (19 not done).
test_open_target_asks_about_password_hashes() { _seed22; _l22env
  out=$(printf 'n\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "15: have the password hashes been copied after the last 14 run?"
  assert_eq "alice,bob,carol" "$(_retired22)"
}
test_open_target_refuses_while_indexing_line_present() { _seed22; _l22env
  printf 'a=b\nhibernate.search.indexing.listeners.enabled=false\n' > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "hibernate.search.indexing.listeners.enabled=false"; assert_contains "$out" "19-rebuild-index.sh"
  assert_not_contains "$out" "Proceed?"; assert_eq "alice,bob,carol" "$(_retired22)"
}
test_open_target_refuses_when_properties_unreadable() { _seed22; _l22env; rm -f "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\ny\ny\ny\ny\ny\n' | ./20-open-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 2 $? "$out"
  assert_contains "$out" "$WORKDIR/openmrs-runtime.properties"; assert_eq "alice,bob,carol" "$(_retired22)"
}

# Tests for 06-lock-target (indexing property and restart; the user lock is in test_lock_backup.sh) and 08-save-counts.

_seed_users6() {
  testdb.sh sql tgt_db "delete from users; delete from person"
  testdb.sh sql tgt_db "insert into person(person_id,date_created,uuid,creator) values(1,now(),'u1',1),(2,now(),'u2',1);
    insert into users(user_id,system_id,username,person_id,date_created,creator,uuid,retired) values
    (11,'a','migrator',1,now(),1,'x1',0),(12,'b','alice',2,now(),1,'x2',0)"
}
_l6env() { cp tests/fixtures/test.env "$WORKDIR/l.env"; local kv; for kv in "$@"; do echo "$kv" >> "$WORKDIR/l.env"; done; }
_penv() { _seed_users6; _l6env "$@"; rm -f "$WORKDIR/openmrs-runtime.properties" "$WORKDIR/tgt.restart" "$WORKDIR/up"; : > "$WORKDIR/up"; }

test_lock_target_adds_indexing_property_and_restarts() { _penv
  printf 'a=b' > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\n' | ./06-lock-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_eq "alice" "$(testdb.sh sql tgt_db "select group_concat(username) from users where retired=1")"
  assert_eq 1 "$(grep -c '^hibernate.search.indexing.listeners.enabled=false$' "$WORKDIR/openmrs-runtime.properties")"
  assert_eq a=b "$(head -n 1 "$WORKDIR/openmrs-runtime.properties")"
  assert_eq restarted "$(cat "$WORKDIR/tgt.restart")"; assert_contains "$out" "is up"
  assert_contains "$out" "puppet"; assert_contains "$out" "nothing is indexed"
  assert_contains "$out" "Next: 07-backup-target.sh"
}
test_lock_target_rerun_writes_nothing_but_asks_restart() { _penv
  printf 'y\ny\ny\n' | ./06-lock-target.sh "$WORKDIR/l.env" >/dev/null 2>&1
  rm -f "$WORKDIR/tgt.restart"
  out=$(printf 'y\n' | ./06-lock-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "0 users to retire"; assert_contains "$out" "already in the file"
  assert_eq 1 "$(grep -c '^hibernate.search.indexing.listeners.enabled=false$' "$WORKDIR/openmrs-runtime.properties")"
  assert_eq restarted "$(cat "$WORKDIR/tgt.restart")"
}
test_lock_target_other_indexing_value_stops() { _penv
  printf 'hibernate.search.indexing.listeners.enabled=true\n' > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\n' | ./06-lock-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 2 $? "$out"
  assert_contains "$out" "another value"; [ ! -e "$WORKDIR/tgt.restart" ] || exit 1
}
test_lock_target_declined_restart_stops() { _penv
  : > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\nn\n' | ./06-lock-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  [ ! -e "$WORKDIR/tgt.restart" ] || exit 1; assert_not_contains "$out" "Next:"
}
test_lock_target_wait_url_timeout_fails() { _penv WAIT_TIMEOUT_SECONDS=1; rm -f "$WORKDIR/up"
  : > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\n' | ./06-lock-target.sh "$WORKDIR/l.env" 2>&1); rc=$?
  [ "$rc" -ne 0 ] || { echo "expected failure: $out"; exit 1; }
  assert_contains "$out" "Timed out"; assert_not_contains "$out" "Next: 07"
}
test_lock_target_runtime_properties_use_file_sudo_prefix() { _penv TARGET_FILE_SUDO=env
  : > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\n' | ./06-lock-target.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "env tee -a"; assert_contains "$out" "env tail -c1"
  assert_eq 1 "$(grep -c '^hibernate.search.indexing.listeners.enabled=false$' "$WORKDIR/openmrs-runtime.properties")"
}

# 08: a docker wrapper answers the object-count SQL (the small test schema can't run it) and passes the rest to the
# test database.
_env08() {
  local realdocker; realdocker=$(command -v docker)
  rm -rf "$WORKDIR/counts" "$WORKDIR/bin"; mkdir -p "$WORKDIR/bin"
  cat > "$WORKDIR/bin/docker" <<FAKE
#!/bin/bash
in=\$(cat)
case "\$in" in *@allergies*) echo "PATIENTS                  = 5" ;; *) printf '%s\n' "\$in" | $realdocker "\$@" ;; esac
FAKE
  chmod +x "$WORKDIR/bin/docker"
  _l6env "SOURCE_DOCKER=$WORKDIR/bin/docker" "TARGET_DOCKER=$WORKDIR/bin/docker"
}
test_save_counts_writes_three_files_and_keeps_existing() { _env08
  out=$(./08-save-counts.sh "$WORKDIR/l.env" </dev/null 2>&1); assert_eq 0 $? "$out"
  assert_contains "$(cat "$WORKDIR/counts/source-before.txt")" "PATIENTS"
  assert_contains "$(cat "$WORKDIR/counts/target-before.txt")" "PATIENTS"
  tab=$(printf '\t')
  grep -qE "^users${tab}[0-9]+\$" "$WORKDIR/counts/target-tables-before.txt" || { echo "no users row"; exit 1; }
  assert_not_contains "$(cat "$WORKDIR/counts/target-tables-before.txt")" "="
  assert_not_contains "$out" "Proceed?"; assert_contains "$out" "Next: 09-build-user-mappings.sh"
  echo keep > "$WORKDIR/counts/source-before.txt"
  out=$(./08-save-counts.sh "$WORKDIR/l.env" </dev/null 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "Keeping the existing"; assert_eq keep "$(cat "$WORKDIR/counts/source-before.txt")"
}
test_save_counts_refuses_during_import() { command -v tmux >/dev/null || return 0; _env08
  export TMUX_TMPDIR="$WORKDIR"; trap 'tmux -S "$WORKDIR/tmux-$(id -u)/default" kill-server >/dev/null 2>&1 || true' EXIT
  tmux new-session -d -s import-patients "sleep 30"
  out=$(./08-save-counts.sh "$WORKDIR/l.env" </dev/null 2>&1); assert_eq 1 $? "$out"
  assert_contains "$out" "'import-patients'"; [ ! -e "$WORKDIR/counts/source-before.txt" ] || exit 1
}

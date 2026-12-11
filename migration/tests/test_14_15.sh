# Tests for 14-import-users-and-providers and 15-copy-password-hashes (HAI-1314). Fake docker for the node run
# (private tmux server); the real test DB for everything else. Seeded fake hashes must never show up
# in output, logs or files.

_have_tmux() { command -v tmux >/dev/null 2>&1; }
_skip_no_tmux() { _have_tmux || { echo "SKIP (tmux not installed)"; return 0; }; return 1; }

# Uuids: _h KIND N -> 38-char-compatible uuid-like string (36 chars).
_h() { printf '%08d-1616-0000-0000-%012d' "$2" "$1"; }

_clear16() { local db; for db in src_db tgt_db; do testdb.sh sql "$db" "delete from user_property; delete from users; delete from person"; done; }
# _user16 db N username password(or NULL) uuid
_user16() {
  local pw=$4; [ "$pw" = NULL ] || pw="'$4'"
  testdb.sh sql "$1" "insert into person(person_id,date_created,uuid,creator) values($2,now(),'p16-$2',1);
    insert into users(user_id,system_id,username,password,salt,person_id,date_created,creator,uuid,retired) values($2,'s$2','$3',$pw,'SALT-$2',$2,now(),1,'$5',0)"
}
_pwof() { testdb.sh sql tgt_db "select concat(ifnull(password,'NULL'),'/',ifnull(salt,'NULL')) from users where uuid='$1'"; }

_setup15() {
  local realdocker; realdocker=$(command -v docker)
  rm -rf "$WORKDIR/srv" "$WORKDIR/tsrv" "$WORKDIR/counts" "$WORKDIR/release" "$WORKDIR/docker.calls" "$WORKDIR/bin" "$WORKDIR/target-users-before-import.txt"
  mkdir -p "$WORKDIR/bin" "$WORKDIR/tsrv/exports" "$WORKDIR/counts"
  echo '{}' > "$WORKDIR/tsrv/exports/a_user.json"; echo '{}' > "$WORKDIR/tsrv/exports/v1_provider.json"
  echo x > "$WORKDIR/counts/source-before.txt"; echo x > "$WORKDIR/counts/target-before.txt"; echo x > "$WORKDIR/counts/target-tables-before.txt"
  write_marker backup-target   # 06 finished for this target, site and mode
  cat > "$WORKDIR/bin/docker" <<FAKE
#!/bin/bash
if [ "\$1" = run ]; then
  echo "\$@" >> $WORKDIR/docker.calls
  # Like the importers: each reads the files of its type directly in exports/ and moves them. b_user and vf_provider
  # fail; w_user is left waiting (as if the run stopped).
  e=$WORKDIR/tsrv/exports; mkdir -p \$e/successful \$e/failed
  case "\$*" in *importUsers.js) t=user ;; *importProviders.js) t=provider ;; *) t=none ;; esac
  for f in \$e/*_\$t.json; do
    [ -e "\$f" ] || continue
    # dep_user fails in the first importUsers pass only (its creator is imported in that pass).
    case "\$f" in *w_user.json) ;; *dep_user.json) if [ "\$(grep -c importUsers $WORKDIR/docker.calls)" = 1 ]; then mv "\$f" \$e/failed/; else mv "\$f" \$e/successful/; fi ;; *b_user.json|*vf_provider.json) mv "\$f" \$e/failed/ ;; *) mv "\$f" \$e/successful/ ;; esac
  done
  echo "INFO All files processed."
  for i in \$(seq 1 100); do [ -e $WORKDIR/release ] && break; sleep 0.2; done
elif [ "\$1" = exec ]; then
  cat | $realdocker "\$@"
fi
FAKE
  chmod +x "$WORKDIR/bin/docker"
  cp tests/fixtures/test.env "$WORKDIR/l.env"
  { echo "SOURCE_SERVER_DIR=$WORKDIR/srv"; echo "TARGET_SERVER_DIR=$WORKDIR/tsrv"
    echo "SOURCE_DOCKER=$WORKDIR/bin/docker"; echo "TARGET_DOCKER=$WORKDIR/bin/docker"; } >> "$WORKDIR/l.env"
  export TMUX_TMPDIR="$WORKDIR" MIGRATION_PROGRESS_SECONDS=1   # the wait checks every second
  trap '_cleanup15' EXIT
  _clear16; _user16 tgt_db 1 daemon NULL "$(_h 1 1)"; _user16 tgt_db 2 alice NULL "$(_h 1 2)"
}
_cleanup15() { tmux -S "$WORKDIR/tmux-$(id -u)/default" kill-server >/dev/null 2>&1 || true; testdb.sh sql tgt_db "set global innodb_flush_log_at_trx_commit = 1" >/dev/null 2>&1 || true; _clear16; }
_run15() { out=$(printf '%s' "$1" | ./14-import-users-and-providers.sh "$WORKDIR/l.env" 2>&1); rc=$?; }

test_import_users_saves_uuid_list_and_runs_node() { _skip_no_tmux && return 0; _setup15
  touch "$WORKDIR/release"
  _run15 $'y\ny\n'; assert_eq 0 $rc "$out"
  assert_eq "# target=local db=tgt_db source=TestSource" "$(head -n 1 "$WORKDIR/target-users-before-import.txt")"
  assert_eq "$(printf '%s\n%s' "$(_h 1 1)" "$(_h 1 2)")" "$(tail -n +2 "$WORKDIR/target-users-before-import.txt" | sort)"
  assert_eq 3 "$(wc -l < "$WORKDIR/target-users-before-import.txt" | tr -d ' ')"
  assert_contains "$out" "tmux session 'import-users'"
  assert_contains "$out" "-v $WORKDIR/tsrv:$WORKDIR/tsrv -w $WORKDIR/tsrv/repo/src mysql:5.6 node importUsers.js"
  assert_contains "$out" 'run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp --network host'
  assert_contains "$out" "import-users-console.log"
  assert_contains "$(cat "$WORKDIR/docker.calls")" "run --rm --user $(id -u):$(id -g) -e HOME=/tmp --network host"
  assert_contains "$(cat "$WORKDIR/tsrv/logs/import-users-console.log")" "All files processed"
  assert_contains "$out" "All 1 exported users are imported: 1 created, 0 mapped to existing target users, none failed."
  assert_contains "$out" "All 1 exported providers are imported: 1 created, 0 mapped to existing target providers, none failed."
  assert_eq "importUsers.js importProviders.js" "$(sed 's/.* node //' "$WORKDIR/docker.calls" | tr '\n' ' ' | sed 's/ $//')"
  assert_contains "$out" "node importUsers.js && "
  assert_contains "$out" "Next: 15-copy-password-hashes.sh"; assert_not_contains "$out" "Run 15 right away"
  assert_not_contains "$out" "NOT ALL USERS"
}
test_import_users_retries_users_whose_creator_was_not_imported_yet() { _skip_no_tmux && return 0; _setup15
  rm -f "$WORKDIR"/tsrv/exports/*.json
  echo '{}' > "$WORKDIR/tsrv/exports/a_user.json"; echo '{}' > "$WORKDIR/tsrv/exports/dep_user.json"
  echo '{}' > "$WORKDIR/tsrv/exports/b_user.json"; echo '{}' > "$WORKDIR/tsrv/exports/p_provider.json"
  touch "$WORKDIR/release"
  _run15 $'y\ny\n'
  # Pass 1: dep and b fail. Pass 2: dep is imported, b fails. Pass 3: b fails again, so no more retries.
  assert_eq "importUsers.js importUsers.js importUsers.js importProviders.js" "$(sed 's/.* node //' "$WORKDIR/docker.calls" | tr '\n' ' ' | sed 's/ $//')"
  assert_contains "$(cat "$WORKDIR/tsrv/logs/import-users-console.log")" "Retrying 2 failed user(s), pass 2"
  assert_contains "$(cat "$WORKDIR/tsrv/logs/import-users-console.log")" "1 user(s) still failed and the last pass imported none of them"
  assert_eq 1 "$(ls "$WORKDIR"/tsrv/exports/failed/*_user.json | wc -l | tr -d ' ')"
  assert_contains "$out" "NOT ALL USERS ARE IMPORTED: 1 failed"
}
test_import_users_shows_progress_while_waiting() { _skip_no_tmux && return 0; _setup15
  echo '{}' > "$WORKDIR/tsrv/exports/c_user.json"; echo '{}' > "$WORKDIR/tsrv/exports/d_user.json"
  ( sleep 3; touch "$WORKDIR/release" ) &
  out=$(printf 'y\ny\n' | MIGRATION_PROGRESS_SECONDS=1 ./14-import-users-and-providers.sh "$WORKDIR/l.env" 2>&1); rc=$?
  wait
  assert_contains "$out" "3 of 3 users processed (3 created, 0 mapped to existing, 0 failed); 0 of 1 providers processed (0 created, 0 mapped to existing, 0 failed) after"
}
test_import_users_failed_users_say_what_to_do() { _skip_no_tmux && return 0; _setup15
  touch "$WORKDIR/release"; echo '{}' > "$WORKDIR/tsrv/exports/b_user.json"
  _run15 $'y\ny\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "users:     successful: 1, failed: 1"
  assert_contains "$out" "NOT ALL USERS ARE IMPORTED: 1 failed, 0 still waiting."
  assert_not_contains "$out" "NOT ALL PROVIDERS"
  assert_contains "$out" "move the"; assert_contains "$out" "files from exports/failed back to exports/"
  assert_not_contains "$out" "Waiting: the run stopped"
  assert_not_contains "$out" "Next:"; assert_not_contains "$out" "All 1 exported"
}
test_import_users_waiting_users_say_run_again() { _skip_no_tmux && return 0; _setup15
  touch "$WORKDIR/release"; echo '{}' > "$WORKDIR/tsrv/exports/w_user.json"
  _run15 $'y\ny\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "NOT ALL USERS ARE IMPORTED: 0 failed, 1 still waiting."
  assert_contains "$out" "Waiting: the run stopped before it got to them. Run this script again."
  assert_not_contains "$out" "Failed: the reason"
}
test_import_users_failed_providers_say_what_to_do() { _skip_no_tmux && return 0; _setup15
  touch "$WORKDIR/release"; echo '{}' > "$WORKDIR/tsrv/exports/vf_provider.json"
  _run15 $'y\ny\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "providers: successful: 1, failed: 1"
  assert_contains "$out" "NOT ALL PROVIDERS ARE IMPORTED: 1 failed, 0 still waiting."
  assert_not_contains "$out" "NOT ALL USERS"; assert_contains "$out" "files from exports/failed back to exports/"
  assert_not_contains "$out" "Next:"
}
test_import_users_rerun_imports_only_the_waiting_providers() { _skip_no_tmux && return 0; _setup15
  # Users imported by an earlier run (as with the 14 that did not import providers); the providers still wait.
  mkdir -p "$WORKDIR/tsrv/exports/successful"; mv "$WORKDIR/tsrv/exports/a_user.json" "$WORKDIR/tsrv/exports/successful/"
  touch "$WORKDIR/release"
  _run15 $'y\ny\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "All 1 exported users are imported"; assert_contains "$out" "All 1 exported providers are imported: 1 created"
  [ -f "$WORKDIR/tsrv/exports/successful/v1_provider.json" ] || { echo "provider not imported"; exit 1; }
}
test_import_users_nothing_waiting_starts_nothing() { _skip_no_tmux && return 0; _setup15
  touch "$WORKDIR/release"
  _run15 $'y\ny\n'; assert_eq 0 $rc "$out"
  _run15 ""; assert_eq 0 $rc "$out"
  assert_contains "$out" "nothing to import, nothing started"; assert_not_contains "$out" "Proceed?"
  assert_contains "$out" "All 1 exported providers are imported"; assert_contains "$out" "Next: 15-copy-password-hashes.sh"
  assert_eq 2 "$(wc -l < "$WORKDIR/docker.calls" | tr -d ' ')"
}
test_import_users_without_exports_says_run_14() { _skip_no_tmux && return 0; _setup15
  rm -f "$WORKDIR/tsrv/exports/"*.json
  _run15 ""; assert_eq 1 $rc "$out"; assert_contains "$out" "run 13-copy-exports.sh first"
  [ ! -e "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }
}
test_import_users_keeps_existing_uuid_list() { _skip_no_tmux && return 0; _setup15
  printf '# target=local db=tgt_db source=TestSource\nkeepme\n' > "$WORKDIR/target-users-before-import.txt"; touch "$WORKDIR/release"
  _run15 $'y\ny\n'; assert_eq 0 $rc "$out"
  assert_eq keepme "$(tail -n 1 "$WORKDIR/target-users-before-import.txt")"
  assert_contains "$out" "Keeping the existing $WORKDIR/target-users-before-import.txt"
}
test_import_users_needs_counts_from_08() { _skip_no_tmux && return 0; _setup15
  rm -f "$WORKDIR/counts/target-tables-before.txt"
  _run15 $'y\ny\n'; assert_eq 2 $rc "$out"; assert_contains "$out" "run 07-save-counts.sh first"
  [ ! -e "$WORKDIR/target-users-before-import.txt" ] || { echo "list written before the check"; exit 1; }
  _setup15; touch "$WORKDIR/release"
  _run15 $'y\ny\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "already saved by step 07 in $WORKDIR/counts"; assert_contains "$out" "The target backup has finished (finished "
}
# HAI-1327: the import waits for the target backup (06), which may run alongside the export.
test_import_users_needs_finished_target_backup() { _skip_no_tmux && return 0; _setup15
  rm -f "$WORKDIR/backup-target.done"
  _run15 $'y\ny\n'; assert_eq 2 $rc "$out"; assert_contains "$out" "Run 06-backup-target.sh to the end first"
  [ ! -e "$WORKDIR/target-users-before-import.txt" ] && [ ! -e "$WORKDIR/docker.calls" ] || { echo "started without the backup"; exit 1; }
  # a marker from another site (or mode) does not count
  printf '# target=local db=tgt_db source=OtherSite mode=test\nfinished\n' > "$WORKDIR/backup-target.done"
  _run15 $'y\ny\n'; assert_eq 2 $rc "$out"; assert_contains "$out" "written for another target, site or mode"
  [ ! -e "$WORKDIR/docker.calls" ] || exit 1
}
test_import_users_refuses_list_from_other_target() { _skip_no_tmux && return 0; _setup15
  printf '# target=otherhost db=tgt_db\nxx\n' > "$WORKDIR/target-users-before-import.txt"
  _run15 $'y\ny\n'; assert_eq 2 $rc "$out"; assert_contains "$out" "is from another target"
  assert_eq xx "$(tail -n 1 "$WORKDIR/target-users-before-import.txt")"
  printf 'xx\n' > "$WORKDIR/target-users-before-import.txt"   # no header at all
  _run15 $'y\ny\n'; assert_eq 2 $rc "$out"
  assert_not_contains "$(tmux ls 2>&1 || true)" "import-users:"
}
test_cleanup_with_TMUX_set_leaves_other_servers_alone() { _skip_no_tmux && return 0
  local sock="$WORKDIR/sentinel.sock"
  tmux -S "$sock" new-session -d -s sentinel "sleep 60" || { echo "cannot start sentinel"; exit 1; }
  export TMUX_TMPDIR="$WORKDIR"
  ( export TMUX="$sock,1,0"; _cleanup15; _cleanup13 )
  tmux -S "$sock" has-session -t =sentinel || { echo "cleanup killed a tmux server it does not own"; tmux -S "$sock" kill-server; exit 1; }
  tmux -S "$sock" kill-server
}
test_flush_set_to_2_then_shown() { _skip_no_tmux && return 0; _setup15
  touch "$WORKDIR/release"
  _run15 $'y\ny\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "SET GLOBAL innodb_flush_log_at_trx_commit = 2"
  assert_contains "$out" "SELECT @@innodb_flush_log_at_trx_commit"
  assert_eq 2 "$(testdb.sh sql tgt_db 'select @@global.innodb_flush_log_at_trx_commit')"
  assert_contains "$out" "innodb_flush_log_at_trx_commit is now: 2"
  case "$out" in *"SET GLOBAL"*"SELECT @@innodb"*) ;; *) echo "flush shown before set"; exit 1 ;; esac
}
test_import_users_not_confirmed_changes_nothing() { _skip_no_tmux && return 0; _setup15
  _run15 $'n\n'; assert_eq 1 $rc "$out"
  assert_eq 1 "$(testdb.sh sql tgt_db 'select @@global.innodb_flush_log_at_trx_commit')"
  assert_not_contains "$(tmux ls 2>&1 || true)" "import-users:"
}
# Run again while it runs (e.g. after the laptop slept, or Ctrl-C): progress, then it waits on and ends with the verdict.
test_import_users_running_waits_with_progress_then_verdict() { _skip_no_tmux && return 0; _setup15
  tmux new-session -d -s import-users "sleep 3"
  mkdir -p "$WORKDIR/tsrv/exports/successful"; mv "$WORKDIR/tsrv/exports/"*.json "$WORKDIR/tsrv/exports/successful/"
  printf '# target=local db=tgt_db source=TestSource\nx\n' > "$WORKDIR/target-users-before-import.txt"
  _run15 ""; assert_eq 0 $rc "$out"
  assert_contains "$out" "The user and provider import is running"; assert_contains "$out" "users:     successful: 1,"
  assert_contains "$out" "Nothing started. Waiting for it to end"
  assert_contains "$out" "... 1 of 1 users processed (1 created, 0 mapped to existing, 0 failed); 1 of 1 providers processed"
  assert_contains "$out" "(before the first import run: 1, so 1 added)"
  assert_contains "$out" "All 1 exported providers are imported"; assert_contains "$out" "Next: 15-copy-password-hashes.sh"
  assert_not_contains "$out" "Proceed?"; [ ! -e "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }
}
test_import_users_works_in_test_mode() { _skip_no_tmux && return 0; _setup15
  touch "$WORKDIR/release"
  _run15 $'y\ny\n'; assert_eq 0 $rc "$out"; assert_not_contains "$out" "Refused in test mode"
}

# ---- 16-copy-password-hashes ----
# src users: A(imported), D(imported), S-B (mapped to target T-B), C (daemon, exists in both).
_seed16() { _clear16
  _user16 src_db 1 ann HASHSEED-1 "$(_h 1 11)"; _user16 src_db 2 dan HASHSEED-2 "$(_h 1 12)"
  _user16 src_db 3 bob HASHSEED-3 "$(_h 1 13)"; _user16 src_db 4 daemon HASHSEED-4 "$(_h 1 14)"
  _user16 src_db 5 nopw NULL "$(_h 1 15)"
  _user16 tgt_db 1 ann RANDOM-1 "$(_h 1 11)"; _user16 tgt_db 2 dan RANDOM-2 "$(_h 1 12)"
  _user16 tgt_db 3 bobt TARGETHASH-B "$(_h 1 23)"; _user16 tgt_db 4 daemon TARGETHASH-C "$(_h 1 14)"
  _user16 tgt_db 5 nopw RANDOM-5 "$(_h 1 15)"
  printf '# target=local db=tgt_db source=TestSource\n%s\n\n%s\n' "$(_h 1 23)" "$(_h 1 14)" > "$WORKDIR/target-users-before-import.txt"
  cp tests/fixtures/test.env "$WORKDIR/l.env"
  trap '_clear16' EXIT
}
_run16() { out=$(printf '%s' "$1" | ./15-copy-password-hashes.sh "$WORKDIR/l.env" 2>&1); rc=$?; }

test_hash_copy_updates_imported_users_only() { _seed16
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_eq "HASHSEED-1/SALT-1" "$(_pwof "$(_h 1 11)")"
  assert_eq "HASHSEED-2/SALT-2" "$(_pwof "$(_h 1 12)")"
  assert_eq "RANDOM-5/SALT-5" "$(_pwof "$(_h 1 15)")"   # no hash on source: unchanged
  assert_contains "$out" "<hashes, secret questions and authenticator-app secrets streamed from source>"
  assert_contains "$out" "Next:"
}
test_hash_copy_skips_mapped_users() { _seed16
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_eq "TARGETHASH-B/SALT-3" "$(_pwof "$(_h 1 23)")"
}
test_hash_copy_skips_preexisting_target_users() { _seed16
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_eq "TARGETHASH-C/SALT-4" "$(_pwof "$(_h 1 14)")"
}
test_hash_copy_output_has_no_hashes() { _seed16
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_not_contains "$out" "HASHSEED"; assert_not_contains "$out" "SALT-"
  assert_contains "$out" "Password hashes updated for 2 imported users"
  assert_eq 0 "$(grep -rl "HASHSEED\|SALT-\|TARGETHASH" "$WORKDIR/logs" 2>/dev/null | wc -l | tr -d ' ')"
}
test_hash_copy_nothing_written_to_workdir() { _seed16
  find "$WORKDIR" -type f ! -path "$WORKDIR/logs/*" | sort > "$WORKDIR/.before"
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  find "$WORKDIR" -type f ! -path "$WORKDIR/logs/*" ! -name .before ! -name .after | sort > "$WORKDIR/.after"
  assert_eq "$(grep -v '\.before$' "$WORKDIR/.before")" "$(cat "$WORKDIR/.after")"
  assert_eq 0 "$(grep -rl "HASHSEED\|SALT-" "$WORKDIR" 2>/dev/null | grep -v '/\.\(before\|after\)$' | wc -l | tr -d ' ')"
}
# HAI-1321: mapped pairs (source uuid -> target uuid) from 08's fyi file; a target retired for its own reason gets the
# source hash if the source user is active or retired only by 03's lock.
_retire16() { testdb.sh sql "$1" "update users set retired = 1, retire_reason = '$3' where uuid = '$2'"; }
_seed16_mapped() { _seed16
  _user16 src_db 6 eve HASHSEED-6 "$(_h 1 16)"; _user16 tgt_db 6 evet TARGETHASH-6 "$(_h 1 26)"   # copy: active / retired
  _user16 src_db 7 fay HASHSEED-7 "$(_h 1 17)"; _user16 tgt_db 7 fayt TARGETHASH-7 "$(_h 1 27)"   # copy: 03's lock / retired
  _user16 src_db 8 gus HASHSEED-8 "$(_h 1 18)"; _user16 tgt_db 8 gust TARGETHASH-8 "$(_h 1 28)"   # no: active / active
  _user16 src_db 9 hal HASHSEED-9 "$(_h 1 19)"; _user16 tgt_db 9 halt TARGETHASH-9 "$(_h 1 29)"   # no: active / only 05's lock
  _user16 src_db 10 ida HASHSEED-10 "$(_h 1 20)"; _user16 tgt_db 10 idat TARGETHASH-10 "$(_h 1 30)" # no: retired for real / retired
  _retire16 tgt_db "$(_h 1 26)" "bulk retired after system migration"
  _retire16 src_db "$(_h 1 17)" "Migrating from TestSource"; _retire16 tgt_db "$(_h 1 27)" "retired during account management"
  _retire16 tgt_db "$(_h 1 29)" "Temp - migrating data"
  _retire16 src_db "$(_h 1 20)" "Left"; _retire16 tgt_db "$(_h 1 30)" "Left"
  printf '%s\n' "$(_h 1 26)" "$(_h 1 27)" "$(_h 1 28)" "$(_h 1 29)" "$(_h 1 30)" >> "$WORKDIR/target-users-before-import.txt"
  mkdir -p "$WORKDIR/mappings"
  { echo "source_uuid,source_username,target_uuid,target_username,source_retired_ignoring_migration_lock,target_retired_ignoring_temp_lock"
    echo "$(_h 1 16),eve,$(_h 1 26),evet,0,1"; echo "$(_h 1 17),fay,$(_h 1 27),fayt,0,1"
    echo "$(_h 1 18),gus,$(_h 1 28),gust,0,1"; echo "$(_h 1 19),hal,$(_h 1 29),halt,0,1"
    echo "$(_h 1 20),ida,$(_h 1 30),idat,0,1"; } > "$WORKDIR/mappings/fyi-retired-differs.csv"
}
test_hash_copy_mapped_users_retired_on_target_only() { _seed16_mapped
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_eq "HASHSEED-6/SALT-6" "$(_pwof "$(_h 1 26)")"
  assert_eq "HASHSEED-7/SALT-7" "$(_pwof "$(_h 1 27)")"
  assert_eq "TARGETHASH-8/SALT-8" "$(_pwof "$(_h 1 28)")"     # active on both: target password kept
  assert_eq "TARGETHASH-9/SALT-9" "$(_pwof "$(_h 1 29)")"     # retired only by 05's lock
  assert_eq "TARGETHASH-10/SALT-10" "$(_pwof "$(_h 1 30)")"   # retired on the source for its own reason
  assert_contains "$out" "Password hashes updated for 2 imported users"
  assert_contains "$out" "Password hashes updated for 2 mapped users retired on the target"
  _run16 $'y\n'; assert_eq 0 $rc "$out"   # re-run: nothing changes, nothing counted
  assert_contains "$out" "Password hashes updated for 0 imported users"; assert_contains "$out" "a re-run shows 0"
  assert_contains "$out" "Password hashes updated for 0 mapped users"
  assert_eq "HASHSEED-6/SALT-6" "$(_pwof "$(_h 1 26)")"
  assert_not_contains "$out" "HASHSEED"
  rm -f "$WORKDIR/mappings/fyi-retired-differs.csv"
}
# HAI-1334: secret question and answer go with the hash and salt; second factor 'secret' only where the source uses it
# and the target account has none.
_secret16() { testdb.sh sql "$1" "update users set secret_question = '$3', secret_answer = '$4' where uuid = '$2'"; }
_tfa16() { testdb.sh sql "$1" "insert into user_property (user_id, property, property_value) select user_id, 'authentication.secondaryType', '$3' from users where uuid = '$2'"; }
_sqof() { testdb.sh sql tgt_db "select concat(ifnull(secret_question,'NULL'),'/',ifnull(secret_answer,'NULL')) from users where uuid='$1'"; }
_tfaof() { testdb.sh sql tgt_db "select ifnull(max(property_value),'NONE') from user_property p join users u on u.user_id = p.user_id where u.uuid='$1' and p.property = 'authentication.secondaryType'"; }
test_hash_copy_copies_secret_question_and_second_factor() { _seed16_mapped
  _secret16 src_db "$(_h 1 11)" "Q-ANN" "ANSWERHASH-1"; _tfa16 src_db "$(_h 1 11)" "secret"        # imported, uses it
  _secret16 src_db "$(_h 1 12)" "Q-DAN" "ANSWERHASH-2"; _tfa16 src_db "$(_h 1 12)" "totp"          # imported, uses TOTP
  _secret16 src_db "$(_h 1 14)" "Q-DAEMON" "ANSWERHASH-4"; _tfa16 src_db "$(_h 1 14)" "secret"     # existed on the target
  _secret16 src_db "$(_h 1 16)" "Q-EVE" "ANSWERHASH-6"; _tfa16 src_db "$(_h 1 16)" "totp, secret"  # mapped, retired on target
  _secret16 src_db "$(_h 1 17)" "Q-FAY" "ANSWERHASH-7"; _tfa16 src_db "$(_h 1 17)" "secret"        # mapped, target has its own
  _tfa16 tgt_db "$(_h 1 27)" "totp"
  _secret16 src_db "$(_h 1 18)" "Q-GUS" "ANSWERHASH-8"; _tfa16 src_db "$(_h 1 18)" "secret"        # mapped, active on both
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_eq "Q-ANN/ANSWERHASH-1" "$(_sqof "$(_h 1 11)")"; assert_eq "secret" "$(_tfaof "$(_h 1 11)")"
  assert_eq "Q-DAN/ANSWERHASH-2" "$(_sqof "$(_h 1 12)")"; assert_eq "NONE" "$(_tfaof "$(_h 1 12)")"
  assert_eq "NULL/NULL" "$(_sqof "$(_h 1 14)")"; assert_eq "NONE" "$(_tfaof "$(_h 1 14)")"
  assert_eq "Q-EVE/ANSWERHASH-6" "$(_sqof "$(_h 1 26)")"; assert_eq "secret" "$(_tfaof "$(_h 1 26)")"
  assert_eq "Q-FAY/ANSWERHASH-7" "$(_sqof "$(_h 1 27)")"; assert_eq "totp" "$(_tfaof "$(_h 1 27)")"
  assert_eq "NULL/NULL" "$(_sqof "$(_h 1 28)")"; assert_eq "NONE" "$(_tfaof "$(_h 1 28)")"
  assert_contains "$out" "Secret questions (HAI-1334): 2 imported and 2 mapped accounts"
  assert_contains "$out" "Second factor added for 1 imported and 1 mapped accounts"
  assert_not_contains "$out" "Q-"; assert_not_contains "$out" "ANSWERHASH"
  assert_eq 0 "$(grep -rl "Q-ANN\|ANSWERHASH" "$WORKDIR" 2>/dev/null | wc -l | tr -d ' ')"
  _run16 $'y\n'; assert_eq 0 $rc "$out"   # re-run: the property is not added twice
  assert_contains "$out" "Second factor added for 0 imported and 0 mapped accounts"
  rm -f "$WORKDIR/mappings/fyi-retired-differs.csv"
}
# HAI-1335: authenticator-app secrets, copied only when the encryption lines match on both servers.
_keys16() { # same|differ|none
  local t="$WORKDIR/openmrs-runtime.properties" sp="$WORKDIR/src-runtime.properties"
  case "$1" in
    same) printf 'a=b\nencryption.vector=VVV\nencryption.key=KKK\n' > "$sp"; printf 'encryption.key=KKK\nx=y\nencryption.vector=VVV\n' > "$t" ;;
    differ) printf 'encryption.key=KKK\n' > "$sp"; printf 'encryption.key=OTHER\n' > "$t" ;;
    none) printf 'a=b\n' > "$sp"; printf 'x=y\n' > "$t" ;;
  esac
  echo "SOURCE_RUNTIME_PROPERTIES=$sp" >> "$WORKDIR/l.env"
}
_totp16() { testdb.sh sql "$1" "replace into user_property (user_id, property, property_value) select user_id, 'authentication.totp.secret', '$3' from users where uuid = '$2'"; }
_totpof() { testdb.sh sql tgt_db "select ifnull(max(property_value),'NONE') from user_property p join users u on u.user_id = p.user_id where u.uuid='$1' and p.property = 'authentication.totp.secret'"; }
test_hash_copy_copies_totp_when_keys_match() { _seed16_mapped; _keys16 same
  _tfa16 src_db "$(_h 1 11)" "totp"; _totp16 src_db "$(_h 1 11)" "ENC-ANN"                                   # imported, app
  _secret16 src_db "$(_h 1 12)" "Q-DAN" "ANSWERHASH-2"; _tfa16 src_db "$(_h 1 12)" "totp, secret"; _totp16 src_db "$(_h 1 12)" "ENC-DAN"
  _tfa16 src_db "$(_h 1 15)" "secret"; _totp16 src_db "$(_h 1 15)" "ENC-STALE"                                # nopw: no hash, skipped
  _tfa16 src_db "$(_h 1 16)" "totp"; _totp16 src_db "$(_h 1 16)" "ENC-EVE"                                   # mapped, retired on target
  _tfa16 src_db "$(_h 1 17)" "totp"; _totp16 src_db "$(_h 1 17)" "ENC-FAY"; _tfa16 tgt_db "$(_h 1 27)" "secret"  # target has its own
  _tfa16 src_db "$(_h 1 18)" "totp"; _totp16 src_db "$(_h 1 18)" "ENC-GUS"                                   # active on both: untouched
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "Authenticator-app secrets: copied, encryption.key/encryption.vector are the same on both servers"
  assert_eq "ENC-ANN" "$(_totpof "$(_h 1 11)")"; assert_eq "totp" "$(_tfaof "$(_h 1 11)")"
  assert_eq "ENC-DAN" "$(_totpof "$(_h 1 12)")"; assert_eq "totp,secret" "$(_tfaof "$(_h 1 12)")"
  assert_eq "NONE" "$(_totpof "$(_h 1 15)")"; assert_eq "NONE" "$(_tfaof "$(_h 1 15)")"
  assert_eq "ENC-EVE" "$(_totpof "$(_h 1 26)")"; assert_eq "totp" "$(_tfaof "$(_h 1 26)")"
  assert_eq "NONE" "$(_totpof "$(_h 1 27)")"; assert_eq "secret" "$(_tfaof "$(_h 1 27)")"
  assert_eq "NONE" "$(_totpof "$(_h 1 28)")"; assert_eq "NONE" "$(_tfaof "$(_h 1 28)")"
  assert_contains "$out" "Authenticator-app secrets (HAI-1335): 2 imported and 1 mapped accounts"
  assert_contains "$out" "Second factor added for 2 imported and 1 mapped accounts"
  assert_not_contains "$out" "ENC-"; assert_not_contains "$out" "KKK"; assert_not_contains "$out" "VVV"
  assert_eq 0 "$(grep -rl "ENC-" "$WORKDIR" 2>/dev/null | wc -l | tr -d ' ')"
  _run16 $'y\n'; assert_eq 0 $rc "$out"   # re-run: same values, nothing added
  assert_contains "$out" "Second factor added for 0 imported and 0 mapped accounts"; assert_eq "ENC-ANN" "$(_totpof "$(_h 1 11)")"
  rm -f "$WORKDIR/mappings/fyi-retired-differs.csv"
}
test_hash_copy_secret_only_when_source_uses_totp() { _seed16; _keys16 same
  _secret16 src_db "$(_h 1 11)" "Q-ANN" "ANSWERHASH-1"; _tfa16 src_db "$(_h 1 11)" "secret"; _totp16 src_db "$(_h 1 11)" "ENC-OLD"
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_eq "NONE" "$(_totpof "$(_h 1 11)")"; assert_eq "secret" "$(_tfaof "$(_h 1 11)")"
}
test_hash_copy_skips_totp_when_keys_differ() { _seed16; _keys16 differ
  _secret16 src_db "$(_h 1 12)" "Q-DAN" "ANSWERHASH-2"; _tfa16 src_db "$(_h 1 12)" "totp,secret"; _totp16 src_db "$(_h 1 12)" "ENC-DAN"
  _tfa16 src_db "$(_h 1 11)" "totp"; _totp16 src_db "$(_h 1 11)" "ENC-ANN"
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "NOT copied, encryption.key/encryption.vector differ"; assert_not_contains "$out" "KKK"; assert_not_contains "$out" "OTHER"
  assert_eq "NONE" "$(_totpof "$(_h 1 11)")"; assert_eq "NONE" "$(_tfaof "$(_h 1 11)")"
  assert_eq "NONE" "$(_totpof "$(_h 1 12)")"; assert_eq "secret" "$(_tfaof "$(_h 1 12)")"   # the secret question still counts
}
test_hash_copy_copies_totp_when_neither_sets_a_key() { _seed16; _keys16 none   # both use OpenMRS's default key (TASKS-680)
  _tfa16 src_db "$(_h 1 11)" "totp"; _totp16 src_db "$(_h 1 11)" "ENC-ANN"
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "Authenticator-app secrets: copied"; assert_eq "ENC-ANN" "$(_totpof "$(_h 1 11)")"
}
test_hash_copy_without_fyi_file_copies_imported_only() { _seed16; rm -f "$WORKDIR/mappings/fyi-retired-differs.csv"
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "fyi-retired-differs.csv not found"
  assert_contains "$out" "Password hashes updated for 0 mapped users"
}
test_hash_copy_refuses_without_before_list() { _seed16
  rm -f "$WORKDIR/target-users-before-import.txt"
  _run16 $'y\n'; assert_eq 1 $rc "$out"; assert_contains "$out" "run 14-import-users-and-providers.sh first"
  assert_eq "RANDOM-1/SALT-1" "$(_pwof "$(_h 1 11)")"
}
test_hash_copy_refuses_list_without_or_with_wrong_header() { _seed16
  printf '%s\n' "$(_h 1 23)" > "$WORKDIR/target-users-before-import.txt"
  _run16 $'y\n'; assert_eq 2 $rc "$out"; assert_contains "$out" "belongs to another target"
  printf '# target=elsewhere db=tgt_db\n%s\n' "$(_h 1 23)" > "$WORKDIR/target-users-before-import.txt"
  _run16 $'y\n'; assert_eq 2 $rc "$out"
  assert_eq "RANDOM-1/SALT-1" "$(_pwof "$(_h 1 11)")"
}
test_hash_copy_not_confirmed_changes_nothing() { _seed16
  _run16 $'n\n'; assert_eq 1 $rc "$out"
  assert_eq "RANDOM-1/SALT-1" "$(_pwof "$(_h 1 11)")"
}
test_hash_copy_skippable_in_test_mode() { _seed16
  echo "SKIP_HASH_COPY_IN_TEST=true" >> "$WORKDIR/l.env"
  _run16 $'y\n'; assert_eq 0 $rc "$out"; assert_contains "$out" "skipped in test mode"
  assert_eq "RANDOM-1/SALT-1" "$(_pwof "$(_h 1 11)")"
}
test_hash_copy_runs_in_real_mode_even_with_skip_setting() { _seed16
  { echo MIGRATION_MODE=real; echo SKIP_HASH_COPY_IN_TEST=true; } >> "$WORKDIR/l.env"
  _run16 $'y\n'; assert_eq 0 $rc "$out"
  assert_eq "HASHSEED-1/SALT-1" "$(_pwof "$(_h 1 11)")"
}
# m6: the before-import list belongs to one target AND one source: a list from another site is refused by 14 and 15.
test_before_list_from_other_source_refused() { _seed16
  printf '# target=local db=tgt_db source=OtherSite\n%s\n' "$(_h 1 23)" > "$WORKDIR/target-users-before-import.txt"
  out=$(printf 'y\n' | ./15-copy-password-hashes.sh "$WORKDIR/l.env" 2>&1); assert_eq 2 $? "$out"; assert_contains "$out" "source=TestSource"
  _skip_no_tmux && return 0; _setup15
  printf '# target=local db=tgt_db source=OtherSite\nxx\n' > "$WORKDIR/target-users-before-import.txt"
  _run15 $'y\ny\n'; assert_eq 2 $rc "$out"; assert_contains "$out" "source=OtherSite"; assert_not_contains "$out" "Proceed?"
}
# m5: importUsers writes the target database: started as kind "cmd".
test_import_users_started_as_cmd_kind() { grep -q 'start_in_tmux tgt import-users cmd ' 14-import-users-and-providers.sh || { echo "14 does not start importUsers as kind cmd"; exit 1; }
  grep -q 'start_in_tmux tgt import-patients cmd ' 16-import-patients-and-relationships.sh || { echo "16 does not start the imports as kind cmd"; exit 1; }; }

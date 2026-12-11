# Tests for 12-export and 13-copy-exports. tmux tests use a private tmux server (TMUX_TMPDIR) and a
# fake docker (SOURCE_DOCKER) so no real export runs and no real tmux session is touched.

_have_tmux() { command -v tmux >/dev/null 2>&1; }
_skip_no_tmux() { _have_tmux || { echo "SKIP (tmux not installed)"; return 0; }; return 1; }

# _setup13: settings with separate server dirs, a fake docker. The fake "run" prints Export summary lines,
# writes one user and one patient json flat into exports/ (the exporters' real layout) and then waits until $WORKDIR/release exists. "exec" passes through to the
# real docker (the test DB), except the object-count SQL, which the small test schema can't run.
_setup13() {
  local realdocker; realdocker=$(command -v docker)
  rm -rf "$WORKDIR/srv" "$WORKDIR/tsrv" "$WORKDIR/counts" "$WORKDIR/release" "$WORKDIR/docker.calls" "$WORKDIR/bin" "$WORKDIR/fail"
  mkdir -p "$WORKDIR/bin" "$WORKDIR/srv"
  cat > "$WORKDIR/bin/docker" <<FAKE
#!/bin/bash
if [ "\$1" = run ]; then
  echo "\$@" >> $WORKDIR/docker.calls
  mkdir -p $WORKDIR/srv/exports
  echo '{}' > $WORKDIR/srv/exports/u1_user.json; echo '{}' > $WORKDIR/srv/exports/p1_patient.json
  echo "Export summary: {\"exported\":1,\"failed\":0} in 1 s"
  for i in \$(seq 1 100); do [ -e $WORKDIR/release ] && break; sleep 0.2; done
  [ ! -e $WORKDIR/fail ] || exit 1
elif [ "\$1" = exec ]; then
  in=\$(cat)
  case "\$in" in *@allergies*) echo "PATIENTS                  = 5" ;; *) printf '%s\n' "\$in" | $realdocker "\$@" ;; esac
fi
FAKE
  chmod +x "$WORKDIR/bin/docker"
  cp tests/fixtures/test.env "$WORKDIR/l.env"
  { echo "SOURCE_SERVER_DIR=$WORKDIR/srv"; echo "TARGET_SERVER_DIR=$WORKDIR/tsrv"
    echo "SOURCE_DOCKER=$WORKDIR/bin/docker"; echo "TARGET_DOCKER=$WORKDIR/bin/docker"; } >> "$WORKDIR/l.env"
  export TMUX_TMPDIR="$WORKDIR" MIGRATION_PROGRESS_SECONDS=1   # 12 waits for the export: check every second
  trap '_cleanup13' EXIT
}
# Only ever the private server under TMUX_TMPDIR, addressed by its socket (never a bare kill-server).
_cleanup13() { tmux -S "$WORKDIR/tmux-$(id -u)/default" kill-server >/dev/null 2>&1 || true; }
_wait_session() { local i; for i in $(seq 1 50); do tmux has-session -t =export 2>/dev/null && return 0; sleep 0.1; done; return 1; }
_wait_gone() { local i; for i in $(seq 1 100); do tmux has-session -t =export 2>/dev/null || return 0; sleep 0.1; done; return 1; }
_run13() { out=$(printf '%s' "$1" | ./12-export.sh "$WORKDIR/l.env" 2>&1); rc=$?; }

test_export_starts_session_with_node_command() { _skip_no_tmux && return 0; _setup13
  ( sleep 3; touch "$WORKDIR/release" ) &
  _run13 $'y\nn\n'; wait; assert_eq 0 $rc "$out"
  assert_contains "$out" "tmux session 'export'"
  assert_contains "$out" 'run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp --network host -v '
  assert_contains "$out" "-v $WORKDIR/srv:$WORKDIR/srv"
  assert_contains "$out" "-w $WORKDIR/srv/repo/src mysql:5.6 sh -c 'node exportUsers.js && node exportProviders.js && node exportPatients.js && node exportRelationships.js'"
  assert_contains "$out" "export-console.log"
  assert_contains "$out" "Started. Waiting for it to finish, with progress every 60 s"
  assert_contains "$out" "... exported so far: patients 1, providers 0, relationships 0, users 1 after"
  assert_contains "$out" "The export session has ended. Running this script again for the summary:"
  assert_contains "$out" "The export has finished"; assert_contains "$out" "Next: 13-copy-exports.sh"
  assert_contains "$(cat "$WORKDIR/docker.calls")" "run --rm --user $(id -u):$(id -g) -e HOME=/tmp --network host -v $WORKDIR/srv:$WORKDIR/srv -w $WORKDIR/srv/repo/src mysql:5.6 sh -c node exportUsers.js"
  assert_contains "$(cat "$WORKDIR/srv/logs/export-console.log")" "Export summary"
  # HAI-1327: no counts and no dossier sequence check here any more (07 and 19 do them)
  [ ! -e "$WORKDIR/counts" ] || { echo "12 saved counts"; exit 1; }; assert_not_contains "$out" "Dossier sequence"
}
test_export_running_waits_with_progress_then_summary() { _skip_no_tmux && return 0; _setup13
  # An export already running (as if this script was stopped with Ctrl-C): this run starts nothing, waits, then sums up.
  mkdir -p "$WORKDIR/srv/exports" "$WORKDIR/srv/logs"
  echo '{}' > "$WORKDIR/srv/exports/u1_user.json"; echo '{}' > "$WORKDIR/srv/exports/p1_patient.json"
  echo 'Export summary: {"exported":1,"failed":0} in 1 s' > "$WORKDIR/srv/logs/export-console.log"
  tmux new-session -d -s export "sleep 3; touch $WORKDIR/srv/logs/export.done"
  _run13 $'n\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "The export is running"
  assert_contains "$out" 'Export summary: {"exported":1,"failed":0}'
  assert_contains "$out" "users: 1"; assert_contains "$out" "patients: 1"; assert_contains "$out" "providers: 0"; assert_contains "$out" "relationships: 0"
  assert_contains "$out" "Nothing started. Waiting for it to end, with progress every 60 s"
  assert_contains "$out" "... exported so far: patients 1, providers 0, relationships 0, users 1 after"
  assert_contains "$out" "The export has finished"; assert_contains "$out" "Next: 13-copy-exports.sh"
  assert_not_contains "$out" "Proceed?"
  [ ! -e "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }   # nothing started
}
test_export_rerun_after_finish_keeps_exports_clear_removes_them() { _skip_no_tmux && return 0; _setup13
  touch "$WORKDIR/release"
  _run13 $'y\nn\n'; assert_eq 0 $rc "$out"
  echo '{}' > "$WORKDIR/srv/exports/old_user.json"
  _run13 $'r\ny\nn\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "The export has finished"; assert_contains "$out" "Export summary: "
  [ -e "$WORKDIR/srv/exports/old_user.json" ] || { echo "re-run removed exports"; exit 1; }
  _run13 $'c\ny\ny\nn\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "rm -rf"
  [ ! -e "$WORKDIR/srv/exports/old_user.json" ] || { echo "old export not cleared"; exit 1; }
}
test_export_stop_answer_changes_nothing() { _skip_no_tmux && return 0; _setup13
  mkdir -p "$WORKDIR/srv/exports"; echo '{}' > "$WORKDIR/srv/exports/a_user.json"
  _run13 $'n\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "did not finish (no finished marker)"; assert_not_contains "$out" "Next: 13"
  [ -e "$WORKDIR/srv/exports/a_user.json" ] || { echo "cleared without asking"; exit 1; }
  assert_not_contains "$(tmux ls 2>&1 || true)" "export:"
}
test_export_finished_then_done_answer_points_to_14() { _skip_no_tmux && return 0; _setup13
  touch "$WORKDIR/release"
  _run13 $'y\nn\n'; assert_eq 0 $rc "$out"
  [ -f "$WORKDIR/srv/logs/export.done" ] || { echo "no finished marker"; exit 1; }
  : > "$WORKDIR/docker.calls"
  _run13 $'n\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "The export has finished"; assert_contains "$out" "Next: 13-copy-exports.sh"
  [ ! -s "$WORKDIR/docker.calls" ] || { echo "started again"; exit 1; }
}
# HAI-1327: the prompt after a finished export compares the lists with the exported files; Enter is the likely answer.
_lists13() { mkdir -p "$WORKDIR/srv/lists"; printf 'u1\n%s' "$1" > "$WORKDIR/srv/lists/users.csv"; printf 'p1\n' > "$WORKDIR/srv/lists/patients.csv"
  : > "$WORKDIR/srv/lists/providers.csv"; : > "$WORKDIR/srv/lists/relationships.csv"; }
test_export_finished_no_failures_enter_goes_on() { _skip_no_tmux && return 0; _setup13
  touch "$WORKDIR/release"; _run13 $'y\nn\n'; assert_eq 0 $rc "$out"
  _lists13 ""; : > "$WORKDIR/docker.calls"
  _run13 $'\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "users: 1 of 1 exported"; assert_contains "$out" "patients: 1 of 1 exported"
  assert_contains "$out" "The export finished with no failures"; assert_contains "$out" "Press Enter to go on to 13"
  assert_contains "$out" "Step 12 finished. Before going on, look at: nothing: every listed item is exported"; assert_contains "$out" "Next: 13-copy-exports.sh"
  [ ! -s "$WORKDIR/docker.calls" ] || { echo "started again"; exit 1; }
}
test_export_finished_with_failures_enter_retries() { _skip_no_tmux && return 0; _setup13
  touch "$WORKDIR/release"; _run13 $'y\nn\n'; assert_eq 0 $rc "$out"
  _lists13 $'u2\nu3\n'; : > "$WORKDIR/docker.calls"
  _run13 $'\nn\n'; assert_eq 1 $rc "$out"   # Enter = retry; n = don't confirm the start
  assert_contains "$out" "users: 1 of 3 exported"; assert_contains "$out" "2 listed item(s) were not exported"
  assert_contains "$out" "Press Enter to retry them"; assert_contains "$out" "Proceed?"
  _run13 $'n\n'; assert_eq 0 $rc "$out"   # n = go on without them
  assert_contains "$out" "they will be missing on the target"; assert_contains "$out" "Next: 13-copy-exports.sh"
  [ ! -s "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }
}
test_export_failed_run_leaves_no_marker() { _skip_no_tmux && return 0; _setup13
  touch "$WORKDIR/fail" "$WORKDIR/release"
  _run13 $'y\nn\n'; assert_eq 1 $rc "$out"   # it waits, then the summary says it did not finish; "n" = stop
  assert_contains "$out" "did not finish"
  [ ! -e "$WORKDIR/srv/logs/export.done" ] || { echo "marker written for a failed run"; exit 1; }
  _run13 $'n\n'; assert_eq 1 $rc "$out"; assert_contains "$out" "did not finish"
  rm -f "$WORKDIR/fail"
}
test_export_clear_not_confirmed_keeps_files() { _skip_no_tmux && return 0; _setup13
  mkdir -p "$WORKDIR/srv/exports"; echo '{}' > "$WORKDIR/srv/exports/a_user.json"
  _run13 $'c\nn\n'; assert_eq 1 $rc "$out"
  [ -e "$WORKDIR/srv/exports/a_user.json" ] || { echo "cleared without confirm"; exit 1; }
}
test_export_runs_in_test_mode_on_source() { _skip_no_tmux && return 0; _setup13
  touch "$WORKDIR/release"
  _run13 $'y\nn\n'; assert_eq 0 $rc "$out"; assert_not_contains "$out" "Refused in test mode"
}

# Fixture: a finished export with review warnings in app.log and the two report CSVs.
# $1 = warning lines in app.log, then B rows in the review csv, C changed cases (one duplicated row) with a review note.
_seed_review() { local l="$WORKDIR/srv/logs" i; mkdir -p "$l" "$WORKDIR/srv/exports/users"; echo '{}' > "$WORKDIR/srv/exports/a_user.json"
  : > "$l/app.log"
  for i in $(seq 1 "$1"); do echo "[t] WARN: patient p$i dose left as it is (review)" >> "$l/app.log"; done
  echo "[t] INFO: unrelated line left as it is" >> "$l/app.log"   # not a warning: not counted
  printf 'rule,patient,list,uuid,details\n' > "$l/source-data-review.csv"
  for i in $(seq 1 "$2"); do printf 'r1,p%s,drugOrders,u%s,"multi\nline"\n' "$i" "$i" >> "$l/source-data-review.csv"; done
  printf 'rule,patient,list,uuid,field,from,to,review\n' > "$l/source-data-fixes.csv"
  for i in $(seq 1 "$3"); do printf 'r2,p%s,orders,c%s,f,1,2,"check it"\n' "$i" "$i" >> "$l/source-data-fixes.csv"; done
  [ "$3" -gt 0 ] && printf 'r2,p1,orders,c1,g,3,4,"check it"\n' >> "$l/source-data-fixes.csv"   # same case again: counted once
  printf 'r3,p9,orders,z9,f,1,2,\n' >> "$l/source-data-fixes.csv"   # no review note: not counted
  return 0; }
test_export_review_check_adds_up() { _skip_no_tmux && return 0; _setup13; _seed_review 5 2 3
  _run13 $'y\nx\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "review warnings in export app.log: 5; rows in source-data-review*.csv: 2; changed cases with a review note in source-data-fixes*.csv: 3 (B + C should equal A)"
  assert_not_contains "$out" "DOES NOT ADD UP"
  assert_contains "$out" "encounters outside their visit (imported without it, see encounters-outside-visit*.csv): 0"
}
test_export_counts_encounters_outside_visit() { _skip_no_tmux && return 0; _setup13; _seed_review 0 0 0
  local l="$WORKDIR/srv/logs"
  printf 'patient,encounter\np1,e1\np1,e2\n' > "$l/encounters-outside-visit.csv"
  printf 'patient,encounter\np2,e3\n' > "$l/encounters-outside-visit-TestSource.csv"   # from an earlier run, already renamed
  _run13 $'y\nx\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "encounters outside their visit (imported without it, see encounters-outside-visit*.csv): 3"
}
test_export_review_check_mismatch_reports_only() { _skip_no_tmux && return 0; _setup13; _seed_review 6 2 3
  _run13 $'y\nx\n'; assert_eq 1 $rc "$out"   # 1 = our "x" stop answer, not a failure of the check
  assert_contains "$out" "review warnings in export app.log: 6; rows in source-data-review*.csv: 2; changed cases with a review note in source-data-fixes*.csv: 3"
  assert_contains "$out" "DOES NOT ADD UP"
}
test_export_review_check_unreadable_csv_skips_comparison() { _skip_no_tmux && return 0; _setup13; _seed_review 2 1 1
  printf 'rule,patient,list,uuid\nr2,p1,orders,c1\n' > "$WORKDIR/srv/logs/source-data-fixes.csv"   # no review column
  _run13 $'y\nx\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "could not read the report CSVs"; assert_not_contains "$out" "DOES NOT ADD UP"
}
test_export_renames_csvs_with_site_idempotent() { _skip_no_tmux && return 0; _setup13; _seed_review 1 1 0
  _run13 $'y\nx\n'; assert_eq 1 $rc "$out"
  local l="$WORKDIR/srv/logs"
  [ -f "$l/source-data-review-TestSource.csv" ] && [ -f "$l/source-data-fixes-TestSource.csv" ] || { echo "not renamed: $(ls "$l")"; exit 1; }
  [ ! -e "$l/source-data-review.csv" ] || { echo "old name left"; exit 1; }
  assert_contains "$out" "source-data-review.csv -> source-data-review-TestSource.csv"
  assert_contains "$out" "it does not re-run the export"
  _run13 $'x\n'; assert_eq 1 $rc "$out"   # nothing to rename: no confirmation asked, the answer goes to the r/c prompt
  assert_not_contains "$out" "Proceed?"
  assert_eq "" "$(ls "$l" | grep 'TestSource-TestSource' || true)"
  # a re-run wrote a new unsuffixed file: its rows are appended, the file goes away
  printf 'r1,p7,drugOrders,u7,more\n' > "$WORKDIR/x.csv"; { echo 'rule,patient,list,uuid,details'; cat "$WORKDIR/x.csv"; } > "$l/source-data-review.csv"
  _run13 $'y\nx\n'; assert_eq 1 $rc "$out"
  [ ! -e "$l/source-data-review.csv" ] || { echo "old name left"; exit 1; }
  assert_eq 4 "$(wc -l < "$l/source-data-review-TestSource.csv" | tr -d ' ')"   # header + the multi-line row (2 lines) + the appended row
}

# ---- 14-copy-exports ----
_setup14() {
  rm -rf "$WORKDIR/srv" "$WORKDIR/tsrv"
  # The exporters' real layout: <uuid>_<type>.json flat in exports/.
  mkdir -p "$WORKDIR/srv/exports"
  echo a > "$WORKDIR/srv/exports/u1_user.json"; echo b > "$WORKDIR/srv/exports/u2_user.json"
  echo c > "$WORKDIR/srv/exports/p1_patient.json"; echo d > "$WORKDIR/srv/exports/v1_provider.json"
  echo e > "$WORKDIR/srv/exports/r1_relationship.json"
  cp tests/fixtures/test.env "$WORKDIR/l.env"
  { echo "SOURCE_SERVER_DIR=$WORKDIR/srv"; echo "TARGET_SERVER_DIR=$WORKDIR/tsrv"; } >> "$WORKDIR/l.env"
  export TMUX_TMPDIR="$WORKDIR"
  trap '_cleanup13' EXIT
}
_run14() { out=$(printf '%s' "$1" | ./13-copy-exports.sh "$WORKDIR/l.env" 2>&1); rc=$?; }

test_copy_exports_counts_match() { _setup14
  _run14 $'y\n'; assert_eq 0 $rc "$out"
  assert_eq b "$(cat "$WORKDIR/tsrv/exports/u2_user.json")"
  assert_contains "$out" "users 2"; assert_contains "$out" "patients 1"; assert_contains "$out" "providers 1"; assert_contains "$out" "relationships 1"
  assert_contains "$out" "tar c -C $WORKDIR/srv exports"
  assert_contains "$out" "mkdir -p $WORKDIR/tsrv && tar xv -C $WORKDIR/tsrv"
  assert_contains "$out" "Copying 5 files"; assert_contains "$out" "copied 5 of 5 files (100%)"; assert_not_contains "$out" "exports/u1_user.json"
  assert_contains "$out" "File counts match"; assert_contains "$out" "Next: 14-import-users-and-providers.sh"
}
test_copy_exports_progress_every_5_percent() { _setup14
  local i; for i in $(seq 1 35); do echo x > "$WORKDIR/srv/exports/q${i}_patient.json"; done   # 40 files: step 2
  _run14 $'y\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "copied 2 of 40 files (5%)"; assert_contains "$out" "copied 40 of 40 files (100%)"
  assert_eq 20 "$(printf '%s\n' "$out" | grep -c '^    copied ')"
}
test_copy_exports_mismatch_fails() { _setup14
  mkdir -p "$WORKDIR/tsrv/exports"; echo stale > "$WORKDIR/tsrv/exports/leftover_user.json"
  _run14 $'y\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "users (source 2, target 3)"; assert_not_contains "$out" "patients ("
  assert_not_contains "$out" "Next:"
}
test_copy_exports_not_confirmed_copies_nothing() { _setup14
  _run14 $'n\n'; assert_eq 1 $rc "$out"; [ ! -e "$WORKDIR/tsrv" ] || { echo "copied without confirm"; exit 1; }
}
test_copy_exports_refuses_while_export_running() { _skip_no_tmux && return 0; _setup14
  tmux new-session -d -s export "sleep 30"
  _run14 $'y\n'; assert_eq 1 $rc "$out"; assert_contains "$out" "still running"
  [ ! -e "$WORKDIR/tsrv" ] || { echo "copied while running"; exit 1; }
}
test_copy_exports_without_exports_fails() { _setup14
  rm -rf "$WORKDIR/srv/exports"
  _run14 $'y\n'; assert_eq 1 $rc "$out"; assert_contains "$out" "run 12-export.sh first"
}
test_copy_exports_works_in_test_mode() { _setup14
  _run14 $'y\n'; assert_eq 0 $rc "$out"; assert_not_contains "$out" "Refused in test mode"
}
test_copy_exports_without_exported_files_fails() { _setup14
  rm -f "$WORKDIR/srv/exports"/*.json
  _run14 $'y\n'; assert_eq 1 $rc "$out"; assert_contains "$out" "run 12-export.sh first"; [ ! -e "$WORKDIR/tsrv" ] || { echo "copied"; exit 1; }
}
test_copy_exports_counts_sub_folders_too() { _setup14
  mkdir -p "$WORKDIR/srv/exports/extra"; echo x > "$WORKDIR/srv/exports/extra/x.json"
  _run14 $'y\n'; assert_eq 0 $rc "$out"; assert_contains "$out" "extra/ 1"; assert_contains "$out" "File counts match"
}
# Copying again after an import would put processed files back at the top level, and the importers would read them again.
test_copy_exports_refuses_after_import_started() {
  for d in successful failed mapped_to_existing; do _setup14
    mkdir -p "$WORKDIR/tsrv/exports/$d"; echo '{}' > "$WORKDIR/tsrv/exports/$d/u1_user.json"
    _run14 $'y\n'; assert_eq 1 $rc "$out ($d)"; assert_contains "$out" "$d"; assert_not_contains "$out" "Proceed?"
    [ ! -e "$WORKDIR/tsrv/exports/u1_user.json" ] || { echo "copied over a started import ($d)"; exit 1; }
  done
}

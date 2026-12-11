# Tests for 16-import-patients-and-relationships and 17-copy-files (HAI-1309). Fake docker for the node runs (private
# tmux server); real python3 with the real tools/*.py for the file copy.

_have_tmux() { command -v tmux >/dev/null 2>&1; }
_skip_no_tmux() { _have_tmux || { echo "SKIP (tmux not installed)"; return 0; }; return 1; }

_cleanup17() { tmux -S "$WORKDIR/tmux-$(id -u)/default" kill-server >/dev/null 2>&1 || true; testdb.sh sql tgt_db "set global innodb_flush_log_at_trx_commit = 1" >/dev/null 2>&1 || true; }

_setup17() {
  rm -rf "$WORKDIR/srv" "$WORKDIR/tsrv" "$WORKDIR/release" "$WORKDIR/docker.calls" "$WORKDIR/bin" "$WORKDIR/sdata" "$WORKDIR/tdata"
  mkdir -p "$WORKDIR/bin" "$WORKDIR/tsrv/logs" "$WORKDIR/srv" "$WORKDIR/sdata" "$WORKDIR/tdata"
  ln -s "$(cd .. && pwd)" "$WORKDIR/srv/repo"; ln -s "$(cd .. && pwd)" "$WORKDIR/tsrv/repo"
  cat > "$WORKDIR/bin/docker" <<FAKE
#!/bin/bash
if [ "\$1" = run ]; then
  echo "\$@" >> $WORKDIR/docker.calls
  case "\$*" in
    *importPatients.js)
      if [ -f $WORKDIR/tsrv/pass1.done ]; then [ -f $WORKDIR/tsrv/exports/f_patient.json ] && [ ! -e $WORKDIR/tsrv/exports/failed/f_patient.json ] && echo ok >> $WORKDIR/tsrv/prep.marker; else mkdir -p $WORKDIR/tsrv/exports/failed; echo {} > $WORKDIR/tsrv/exports/failed/f_patient.json; touch $WORKDIR/tsrv/pass1.done; fi
      echo "[t] INFO: Starting import of 3 patient files with batch size 5."
      echo "[t] INFO: Successfully processed patient from file a_patient.json"
      echo "[t] INFO: Successfully processed patient from file b_patient.json"
      echo "[t] INFO: File c_patient.json moved to /x/failed due to errors."
      echo "[t] INFO: Progress: 3/3 patients in 1s (3.00 patients/s)."
      printf '%s\n' "[t] error: Error processing file c: DrugOrder.quantity is required" "[t] error: Obs.value bad" "[t] error: Obs.value bad" "[t] error: request failed with status code 400" > $WORKDIR/tsrv/logs/app.log ;;
  esac
  for i in \$(seq 1 100); do [ -e $WORKDIR/release ] && break; sleep 0.2; done
elif [ "\$1" = exec ]; then
  cat | $(command -v docker) "\$@"
fi
FAKE
  chmod +x "$WORKDIR/bin/docker"
  cp tests/fixtures/test.env "$WORKDIR/l.env"
  { echo "SOURCE_SERVER_DIR=$WORKDIR/srv"; echo "TARGET_SERVER_DIR=$WORKDIR/tsrv"
    echo "SOURCE_DOCKER=$WORKDIR/bin/docker"; echo "TARGET_DOCKER=$WORKDIR/bin/docker"
    echo "SOURCE_DATA_DIR=$WORKDIR/sdata"; echo "TARGET_DATA_DIR=$WORKDIR/tdata"
    echo "COPY_DIRS=\"complex_obs storage person_images\""
    echo "TARGET_FILE_OWNER=$(id -un):$(id -gn)"; } >> "$WORKDIR/l.env"
  export TMUX_TMPDIR="$WORKDIR" MIGRATION_PROGRESS_SECONDS=1   # the wait checks every second
  trap '_cleanup17' EXIT
}
_run17() { out=$(printf '%s' "$1" | ./16-import-patients-and-relationships.sh "$WORKDIR/l.env" 2>&1); rc=$?; }
_run18() { out=$(printf '%s' "$1" | ./17-copy-files.sh "$WORKDIR/l.env" 2>&1); rc=$?; }
_wait17() { local i; for i in $(seq 1 100); do tmux_running tgt import-patients || return 0; sleep 0.2; done; echo "session did not end"; exit 1; }

test_failure_classes_extracted() { _skip_no_tmux && return 0; _setup17
  tmux new-session -d -s import-patients "sleep 2"; touch "$WORKDIR/tsrv/logs/import-patients.done"
  cat > "$WORKDIR/tsrv/logs/app.log" <<'LOG'
[t] error: Error processing file x: DrugOrder.quantity is required
[t] error: Error processing file y: DrugOrder.quantity is required
[t] error: Obs.value bad
[t] error: request failed with status code 400
LOG
  _run17 ""; assert_eq 0 $rc "$out"   # waits for the session, then the summary; no to another pass
  assert_contains "$out" "2 DrugOrder.quantity"; assert_contains "$out" "1 Obs.value"; assert_contains "$out" "1 status code 400"
}
# Run again while it runs (e.g. after the laptop slept, or Ctrl-C): progress, then it waits on and ends with the summary.
test_import_patients_running_waits_with_progress_then_summary() { _skip_no_tmux && return 0; _setup17
  tmux new-session -d -s import-patients "sleep 3"; touch "$WORKDIR/tsrv/logs/import-patients.done"
  printf '%s\n' "[t] INFO: Starting import of 10 patient files" "[t] INFO: Successfully processed patient from file a" "[t] INFO: Successfully processed patient from file b" "[t] INFO: File c moved to /x/failed due to errors." "[t] INFO: Progress: 3/10 patients in 1s (3.00 patients/s)." > "$WORKDIR/tsrv/logs/import-patients-console.log"
  _run17 ""; assert_eq 0 $rc "$out"
  assert_contains "$out" "successful: 2"; assert_contains "$out" "failed: 1"; assert_contains "$out" "left: 7"
  assert_contains "$out" "Nothing started. Waiting for it to end"
  assert_contains "$out" "... patient pass 1: 3 of 10 processed (2 successful, 1 failed), 3.00 patients/s after"
  assert_contains "$out" "The patient import has finished"; assert_contains "$out" "Next: 17-copy-files.sh"
  [ ! -e "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }
}
test_import_patients_refuses_while_import_users_runs() { _skip_no_tmux && return 0; _setup17
  tmux new-session -d -s import-users "sleep 30"
  _run17 $'y\ny\n'; assert_eq 1 $rc "$out"; assert_contains "$out" "import-users"
  assert_not_contains "$(tmux ls 2>&1 || true)" "import-patients:"
}
test_import_patients_refuses_while_providers_wait() { _skip_no_tmux && return 0; _setup17
  mkdir -p "$WORKDIR/tsrv/exports"; echo {} > "$WORKDIR/tsrv/exports/v1_provider.json"
  _run17 $'y\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "1 provider file(s) are still waiting"; assert_contains "$out" "Run 14-import-users-and-providers.sh"
  assert_not_contains "$out" "Proceed?"; [ ! -e "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }
}
test_import_patients_asks_when_providers_failed() { _skip_no_tmux && return 0; _setup17
  mkdir -p "$WORKDIR/tsrv/exports/failed"; echo {} > "$WORKDIR/tsrv/exports/failed/v1_provider.json"
  _run17 $'n\n'; assert_eq 1 $rc "$out"
  assert_contains "$out" "WARNING: 1 provider(s) failed to import"; assert_contains "$out" "start the patient import anyway"
  [ ! -e "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }
  touch "$WORKDIR/release"
  _run17 $'y\ny\n'; assert_eq 0 $rc "$out"; assert_contains "$out" "tmux session 'import-patients'"
}
test_import_patients_runs_chain_then_finishes() { _skip_no_tmux && return 0; _setup17
  touch "$WORKDIR/release"
  _run17 $'y\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "tmux session 'import-patients'"
  assert_contains "$out" "node importPatients.js && "; assert_contains "$out" "node importRelationships.js"
  assert_contains "$out" "-v $WORKDIR/tsrv:$WORKDIR/tsrv -w $WORKDIR/tsrv/repo/src mysql:5.6 node importPatients.js"
  assert_not_contains "$out" "importProviders"
  assert_contains "$out" "import-patients-console.log"
  _wait17
  assert_contains "$(cat "$WORKDIR/tsrv/prep.marker" 2>/dev/null)" "ok"
  assert_eq "importPatients.js importPatients.js importRelationships.js" "$(sed 's/.* node //' "$WORKDIR/docker.calls" | tr '\n' ' ' | sed 's/ $//')"
  [ -f "$WORKDIR/tsrv/patients-failed-pass1/f_patient.json" ] || { echo "no pass1 copy"; exit 1; }
  testdb.sh sql tgt_db "set global innodb_flush_log_at_trx_commit = 2"
  _run17 $'y\nn\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "SET GLOBAL innodb_flush_log_at_trx_commit = 1"
  assert_eq 1 "$(testdb.sh sql tgt_db 'select @@global.innodb_flush_log_at_trx_commit')"
  assert_contains "$out" "innodb_flush_log_at_trx_commit is now: 1"
  assert_contains "$out" "1 DrugOrder.quantity"
  assert_contains "$out" "Next: 17-copy-files.sh"
}
# Finished with nothing left in exports/failed: says it is done and names step 17, without asking.
test_import_patients_finished_without_failures_is_done() { _skip_no_tmux && return 0; _setup17
  touch "$WORKDIR/tsrv/logs/import-patients.done"; echo "[t] INFO: Starting import of 3 patient files" > "$WORKDIR/tsrv/logs/import-patients-console.log"
  _run17 ""; assert_eq 0 $rc "$out"
  assert_contains "$out" "All patient files are imported"; assert_contains "$out" "Next: 17-copy-files.sh"
  assert_not_contains "$out" "Proceed?"
  [ ! -e "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }
}
# Finished with files left in exports/failed: says how many, asks; no ends the step without starting anything.
test_import_patients_finished_with_failures_asks() { _skip_no_tmux && return 0; _setup17
  touch "$WORKDIR/tsrv/logs/import-patients.done"; echo "[t] INFO: Starting import of 3 patient files" > "$WORKDIR/tsrv/logs/import-patients-console.log"
  mkdir -p "$WORKDIR/tsrv/exports/failed"; echo {} > "$WORKDIR/tsrv/exports/failed/x_patient.json"; echo {} > "$WORKDIR/tsrv/exports/failed/y_patient.json"
  echo {} > "$WORKDIR/tsrv/exports/failed/v_provider.json"   # not a patient file: not counted
  _run17 $'n\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "2 patient file(s) still failed after both patient passes"
  assert_contains "$out" "retries the 2 failed patient file(s)"
  assert_contains "$out" "Next: 17-copy-files.sh"
  [ -e "$WORKDIR/tsrv/logs/import-patients.done" ] || { echo "marker removed"; exit 1; }
  [ ! -e "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }
}
test_import_patients_not_confirmed_starts_nothing() { _skip_no_tmux && return 0; _setup17
  _run17 $'n\n'; assert_eq 1 $rc "$out"
  assert_not_contains "$(tmux ls 2>&1 || true)" "import-patients:"
}

# ---- 18 ----
test_copy_files_declined_leaves_no_marker() { _setup17; _mk18 complex_obs one a.txt
  echo old > "$WORKDIR/copy-files.done"
  _run18 $'n\n'; assert_eq 1 $rc "$out"
  [ ! -e "$WORKDIR/copy-files.done" ] || { echo "marker left from an earlier run"; exit 1; }
}
_mk18() { mkdir -p "$WORKDIR/sdata/$1/2024"; echo "$2" > "$WORKDIR/sdata/$1/2024/$3"; }

test_copy_files_merges_into_same_named_dir() { _setup17
  _mk18 complex_obs one a.txt; _mk18 complex_obs two b.txt; _mk18 storage s s.txt
  mkdir -p "$WORKDIR/tdata/complex_obs/2024"; echo old > "$WORKDIR/tdata/complex_obs/2024/z.txt"
  _run18 $'y\ny\ny\ny\ny\ny\ny\ny\n'; assert_eq 0 $rc "$out"
  assert_eq one "$(cat "$WORKDIR/tdata/complex_obs/2024/a.txt")"; assert_eq two "$(cat "$WORKDIR/tdata/complex_obs/2024/b.txt")"
  assert_eq old "$(cat "$WORKDIR/tdata/complex_obs/2024/z.txt")"; assert_eq s "$(cat "$WORKDIR/tdata/storage/2024/s.txt")"
  [ ! -e "$WORKDIR/tdata/2024" ] || { echo "extracted into the parent"; exit 1; }
  assert_contains "$out" "complex_obs: source 2 files, target 3 files"
  assert_contains "$out" "storage: source 1 files, target 1 files"
  assert_contains "$out" "conflicts: 0"; assert_contains "$out" "Next: 18-verify.sh"
  marker_done copy-files || { echo "no copy-files marker"; exit 1; }
  assert_contains "$out" "create_archive.py --source-dir $WORKDIR/sdata/complex_obs --output $WORKDIR/srv/files-complex_obs.zip"
  assert_contains "$out" "merge_extract.py --zip $WORKDIR/tsrv/files-complex_obs.zip --dest-dir $WORKDIR/tdata/complex_obs --conflict-log $WORKDIR/tsrv/logs/conflicts-complex_obs.csv"
  assert_contains "$out" "chown -R $(id -un):$(id -gn) $WORKDIR/tdata/complex_obs"
}
test_copy_files_skips_missing_dir() { _setup17
  _mk18 storage s s.txt
  _run18 $'y\ny\ny\ny\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "complex_obs: skipped (not in $WORKDIR/sdata)"; assert_contains "$out" "person_images: skipped"
  assert_eq s "$(cat "$WORKDIR/tdata/storage/2024/s.txt")"
}
test_copy_files_conflict_not_overwritten() { _setup17
  _mk18 storage new s.txt; _mk18 storage other t.txt
  mkdir -p "$WORKDIR/tdata/storage/2024"; echo keep > "$WORKDIR/tdata/storage/2024/s.txt"
  _run18 $'y\ny\ny\ny\n'; assert_eq 0 $rc "$out"
  assert_eq keep "$(cat "$WORKDIR/tdata/storage/2024/s.txt")"; assert_eq other "$(cat "$WORKDIR/tdata/storage/2024/t.txt")"
  assert_contains "$out" "storage: conflicts: 1 (existing files were kept; see $WORKDIR/tsrv/logs/conflicts-storage.csv)"
}
test_copy_files_not_confirmed_changes_nothing() { _setup17
  _mk18 storage s s.txt
  _run18 $'y\nn\n'; assert_eq 1 $rc "$out"
  [ ! -e "$WORKDIR/tdata/storage" ] || { echo "target written"; exit 1; }
}

# The merge refuses an archive with an entry outside --dest-dir ("..", absolute, or through a symlink) and writes nothing.
_zip17() { python3 -I -c 'import sys, zipfile
z = zipfile.ZipFile(sys.argv[1], "w")
for n in sys.argv[2:]: z.writestr(n, "x")
z.close()' "$@"; }
test_merge_extract_refuses_paths_outside_dest() {
  local d="$WORKDIR/mx" out rc
  for bad in "../escaped.txt" "/tmp/abs-$$.txt" "a/../../escaped.txt"; do
    rm -rf "$d"; mkdir -p "$d/dest"
    _zip17 "$d/a.zip" ok.txt "$bad"
    out=$(python3 -I ../tools/merge_extract.py --zip "$d/a.zip" --dest-dir "$d/dest" --conflict-log "$d/c.csv" 2>&1); rc=$?
    assert_eq 2 "$rc" "($bad)"; assert_contains "$out" "Nothing extracted"
    assert_eq "" "$(ls -A "$d/dest")" "(nothing written for $bad)"
    [ ! -e "$d/escaped.txt" ] && [ ! -e "/tmp/abs-$$.txt" ] || { echo "  file written outside dest for $bad"; exit 1; }
  done
}
test_merge_extract_refuses_symlinked_dir_in_dest() {
  local d="$WORKDIR/mx" out rc
  rm -rf "$d"; mkdir -p "$d/dest" "$d/elsewhere"; ln -s "$d/elsewhere" "$d/dest/link"
  _zip17 "$d/a.zip" link/x.txt
  out=$(python3 -I ../tools/merge_extract.py --zip "$d/a.zip" --dest-dir "$d/dest" --conflict-log "$d/c.csv" 2>&1); rc=$?
  assert_eq 2 "$rc"; assert_eq "" "$(ls -A "$d/elsewhere")"
}
test_create_archive_skips_symlinks() {
  local d="$WORKDIR/ca" out
  rm -rf "$d"; mkdir -p "$d/src/sub" "$d/outside"; echo secret > "$d/outside/s.txt"; echo data > "$d/src/sub/f.txt"
  ln -s "$d/outside/s.txt" "$d/src/linked.txt"; ln -s "$d/outside" "$d/src/linkdir"
  out=$(python3 -I ../tools/create_archive.py --source-dir "$d/src" --output "$d/a.zip")
  assert_contains "$out" "Archived 1 file(s)"; assert_contains "$out" "Skipped 1 symlink(s)"
  assert_eq "sub/f.txt" "$(python3 -I -c 'import sys, zipfile; print(" ".join(zipfile.ZipFile(sys.argv[1]).namelist()))' "$d/a.zip")"
}

test_import_patients_restart_after_completed_run() { _skip_no_tmux && return 0; _setup17
  echo old-console > "$WORKDIR/tsrv/logs/import-patients-console.log"; touch "$WORKDIR/tsrv/logs/import-patients.done"; touch "$WORKDIR/release"
  mkdir -p "$WORKDIR/tsrv/exports/failed"; echo {} > "$WORKDIR/tsrv/exports/failed/x_patient.json"   # a run is offered only when files are left
  _run17 $'y\ny\ny\ny\ny\nn\n'; assert_eq 0 $rc "$out"   # ... then, after the wait: flush back to 1, nothing left, so done
  assert_contains "$out" "1 patient file(s) still failed after both patient passes"
  assert_contains "$out" "The import session has ended"
  assert_eq old-console "$(cat "$WORKDIR"/tsrv/logs/import-patients-console.2*.log)"
  assert_contains "$out" "tmux session 'import-patients'"
  _wait17; assert_contains "$(cat "$WORKDIR/tsrv/logs/import-patients-console.log")" "Starting import of 3"
}
test_import_patients_decline_restart_changes_nothing() { _skip_no_tmux && return 0; _setup17
  echo old-console > "$WORKDIR/tsrv/logs/import-patients-console.log"
  _run17 $'n\n'; assert_eq 1 $rc "$out"
  assert_eq old-console "$(cat "$WORKDIR/tsrv/logs/import-patients-console.log")"
  [ -z "$(ls "$WORKDIR"/tsrv/logs/import-patients-console.2*.log 2>/dev/null)" ] || { echo "rotated"; exit 1; }
  assert_not_contains "$(tmux ls 2>&1 || true)" "import-patients:"
  touch "$WORKDIR/tsrv/logs/import-patients.done"
  _run17 $'n\n'; assert_eq 0 $rc "$out"; assert_contains "$out" "Next: 17-copy-files.sh"
  [ -e "$WORKDIR/tsrv/logs/import-patients.done" ] || { echo "marker removed"; exit 1; }
}
test_import_patients_ended_early_offers_restart() { _skip_no_tmux && return 0; _setup17
  echo "docker: failed to start" > "$WORKDIR/tsrv/logs/import-patients-console.log"; touch "$WORKDIR/release"
  _run17 $'y\ny\ny\ny\ny\nn\n'; assert_eq 0 $rc "$out"
  assert_contains "$out" "did not finish"
  assert_eq "docker: failed to start" "$(cat "$WORKDIR"/tsrv/logs/import-patients-console.2*.log)"
  assert_contains "$out" "tmux session 'import-patients'"
}
# I3: 16 does not start while the verification runs.
test_import_patients_refuses_while_verify_runs() { _skip_no_tmux && return 0; _setup17
  tmux new-session -d -s verify "sleep 30"
  _run17 $'y\n'; assert_eq 1 $rc "$out"; assert_contains "$out" "'verify'"; assert_not_contains "$out" "Proceed?"
  [ ! -e "$WORKDIR/docker.calls" ] || { echo "started"; exit 1; }
}

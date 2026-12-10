# Tests for 20-rebuild-index.sh (curl is a stub on PATH recording argv and stdin).
_l20env() { cp tests/fixtures/test.env "$WORKDIR/l.env"; local kv; for kv in "$@"; do echo "$kv" >> "$WORKDIR/l.env"; done; }

_PWFILE() { printf '%s\n' 'S3cret"pw\x' > "$WORKDIR/pw"; export MIGRATION_PROMPT_PW_FILE="$WORKDIR/pw"; }
# Stub curl: appends argv (one line per call) and stdin to files; the rebuild POST fails (exit 22) when STUB_CURL_FAIL is set
# (the patient search answers from $WORKDIR/curl.reply).
_stub_curl() {
  mkdir -p "$WORKDIR/stub"
  cat > "$WORKDIR/stub/curl" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$WORKDIR/curl.argv"
case "$*" in *"--config -"*) cat >> "$WORKDIR/curl.stdin" ;; esac
case "$*" in
  *searchindexupdate*) [ -z "${STUB_CURL_FAIL:-}" ] || exit 22 ;;
  *"/patient?identifier="*) cat "$WORKDIR/curl.reply" 2>/dev/null ;;
esac
exit 0
STUB
  chmod +x "$WORKDIR/stub/curl"
  rm -f "$WORKDIR/curl.argv" "$WORKDIR/curl.stdin" "$WORKDIR/curl.reply"
  export PATH="$WORKDIR/stub:$PATH"
}
# TARGET_SERVER_DIR is $WORKDIR in test.env: 20 needs the finished markers of 17 and 19 in $WORKDIR/logs.
_env20() { _l20env "$@"; _stub_curl; _PWFILE
  rm -f "$WORKDIR/openmrs-runtime.properties" "$WORKDIR/tgt.restart" "$WORKDIR/up"; : > "$WORKDIR/up"
  mkdir -p "$WORKDIR/logs"; : > "$WORKDIR/logs/import-patients.done"; : > "$WORKDIR/logs/verify.done"
  _seq20 500 500
  export TMUX_TMPDIR="$WORKDIR"; trap 'tmux -S "$WORKDIR/tmux-$(id -u)/default" kill-server >/dev/null 2>&1 || true' EXIT
}
# _seq20 SOURCE TARGET: the dossier sequence (prefix TST) on each test database (empty = no row).
_seq20() {
  local db v
  for db in src_db tgt_db; do
    [ "$db" = src_db ] && v=$1 || v=$2
    testdb.sh sql "$db" "delete from idgen_seq_id_gen"
    [ -z "$v" ] || testdb.sh sql "$db" "insert into idgen_seq_id_gen(id,next_sequence_value,base_character_set,first_identifier_base,prefix) values(1,$v,'0123456789','0','TST')"
  done
}
_tseq() { testdb.sh sql tgt_db "select next_sequence_value from idgen_seq_id_gen where prefix='TST'"; }
_idx() { printf 'hibernate.search.indexing.listeners.enabled=false\n' > "$WORKDIR/openmrs-runtime.properties"; }

# HAI-1327: the dossier sequence copy (was 08) runs before 20's restart: pihcore checks the generator at startup.
test_dossier_sequence_copied_before_restart() { _env20; _seq20 500 100; _idx
  out=$(printf 'y\ny\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_eq 500 "$(_tseq)"; assert_contains "$out" "next_sequence_value: source 500, target 100"
  assert_contains "$out" "Target next_sequence_value is now 500 (same as the source)"
  w=${out%%Target next_sequence_value is now*}; r=${out%%restart the target*}
  [ ${#w} -lt ${#r} ] || { echo "sequence not copied before the restart"; exit 1; }
  assert_eq restarted "$(cat "$WORKDIR/tgt.restart")"; assert_contains "$out" "Next: 22-open-target.sh"
}
test_dossier_equal_skips_write() { _env20; _idx
  out=$(printf 'y\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "already equal"; assert_eq 500 "$(_tseq)"
}
test_dossier_missing_row_stops() { _env20; _seq20 500 ""; _idx
  out=$(printf 'y\ny\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 2 $? "$out"
  assert_contains "$out" "TST"; _assert20_untouched
}
test_dossier_lower_source_requires_retype() { _env20; _seq20 50 100; _idx
  out=$(printf '50\ny\ny\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_eq 50 "$(_tseq)"; assert_contains "$out" "LOWER"
  _env20; _seq20 50 100; _idx
  out=$(printf '51\ny\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out"
  assert_eq 100 "$(_tseq)"; _assert20_untouched
}
test_dossier_declined_changes_nothing() { _env20; _seq20 500 100; _idx
  printf 'n\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" >/dev/null 2>&1; assert_eq 1 $?
  assert_eq 100 "$(_tseq)"; _assert20_untouched
}
test_dossier_changed_restarts_even_without_indexing_line() { _env20; _seq20 500 100
  printf 'a=b\n' > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_eq 500 "$(_tseq)"; assert_eq restarted "$(cat "$WORKDIR/tgt.restart")"
  assert_contains "$out" "the dossier sequence changed"
}

# I3: 20 must not restart the target or rebuild the index under a running import or verify, nor before both finished.
_assert20_untouched() { assert_eq 1 "$(grep -c indexing "$WORKDIR/openmrs-runtime.properties")"; [ ! -e "$WORKDIR/tgt.restart" ] && [ ! -s "$WORKDIR/curl.stdin" ] || { echo "changed something"; exit 1; }; }
test_rebuild_refuses_while_import_or_verify_runs() { command -v tmux >/dev/null || return 0
  for s in import-users import-patients verify; do _env20
    printf 'hibernate.search.indexing.listeners.enabled=false\n' > "$WORKDIR/openmrs-runtime.properties"
    tmux new-session -d -s "$s" "sleep 30"
    out=$(printf 'y\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out ($s)"
    assert_contains "$out" "'$s'"; assert_not_contains "$out" "Proceed?"; _assert20_untouched
    tmux kill-session -t "$s"
  done
}
test_rebuild_refuses_before_import_and_verify_finished() {
  for m in import-patients.done verify.done; do _env20
    printf 'hibernate.search.indexing.listeners.enabled=false\n' > "$WORKDIR/openmrs-runtime.properties"
    rm -f "$WORKDIR/logs/$m"
    out=$(printf 'y\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 1 $? "$out ($m)"
    assert_contains "$out" "$m"; assert_not_contains "$out" "Proceed?"; _assert20_untouched
  done
  rm -f "$WORKDIR/logs/import-patients.done" "$WORKDIR/logs/verify.done"
}

test_indexing_line_removed() { _env20
  printf 'a=b\nhibernate.search.indexing.listeners.enabled=false\nc=d\n' > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_eq 0 "$(grep -c 'indexing' "$WORKDIR/openmrs-runtime.properties")"
  assert_eq "a=b c=d" "$(tr '\n' ' ' < "$WORKDIR/openmrs-runtime.properties" | sed 's/ $//')"
  assert_eq restarted "$(cat "$WORKDIR/tgt.restart")"
  assert_contains "$out" "puppet can run on the target again now"; assert_contains "$out" "Next: 22-open-target.sh"
}
test_indexing_line_absent_skips() { _env20
  printf 'a=b\n' > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "not in"; [ ! -e "$WORKDIR/tgt.restart" ] || { echo "restarted although nothing changed"; exit 1; }
  assert_eq a=b "$(cat "$WORKDIR/openmrs-runtime.properties")"
}
test_missing_properties_file_fails() { _env20
  rm -f "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); rc=$?
  assert_eq 2 "$rc" "$out"
  assert_contains "$out" "$WORKDIR/openmrs-runtime.properties"; assert_not_contains "$out" "nothing to remove"
  assert_not_contains "$out" "Next: 22"; [ ! -e "$WORKDIR/tgt.restart" ] || exit 1
  [ ! -s "$WORKDIR/curl.stdin" ] || exit 1
}
test_failing_sudo_is_not_treated_as_absent() { _env20
  printf '#!/bin/sh\nexit 1\n' > "$WORKDIR/stub/failsudo"; chmod +x "$WORKDIR/stub/failsudo"
  _l20env TARGET_FILE_SUDO=failsudo
  printf 'hibernate.search.indexing.listeners.enabled=false\n' > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); rc=$?
  assert_eq 2 "$rc" "$out"
  assert_contains "$out" "$WORKDIR/openmrs-runtime.properties"; assert_not_contains "$out" "nothing to remove"
  assert_not_contains "$out" "Next: 22"; [ ! -e "$WORKDIR/tgt.restart" ] || exit 1
  [ ! -s "$WORKDIR/curl.stdin" ] || exit 1
  assert_eq 1 "$(grep -c indexing "$WORKDIR/openmrs-runtime.properties")"
}
test_rebuild_password_not_in_argv() { _env20
  : > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  argv=$(cat "$WORKDIR/curl.argv")
  assert_contains "$argv" "searchindexupdate"; assert_contains "$argv" "--config -"; assert_contains "$argv" '{"async": false}'; assert_contains "$argv" "--max-time"; assert_contains "$argv" "--fail"
  assert_not_contains "$argv" "S3cret"; assert_not_contains "$out" "S3cret"
  assert_contains "$(cat "$WORKDIR/curl.stdin")" 'user = "migrator:S3cret\"pw\\x"'
}
test_rebuild_declined_does_not_post() { _env20
  : > "$WORKDIR/openmrs-runtime.properties"
  printf 'n\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" >/dev/null 2>&1; assert_eq 1 $?
  [ ! -s "$WORKDIR/curl.stdin" ] || exit 1
}
test_rebuild_curl_failure_fails() { _env20; export STUB_CURL_FAIL=1
  : > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); rc=$?; unset STUB_CURL_FAIL
  [ "$rc" -ne 0 ] || { echo "expected failure: $out"; exit 1; }
  assert_not_contains "$out" "Next: 22"; assert_not_contains "$out" "puppet can run"
}
test_indexing_line_uses_file_sudo_prefix() { _env20 TARGET_FILE_SUDO=env
  printf 'hibernate.search.indexing.listeners.enabled=false\n' > "$WORKDIR/openmrs-runtime.properties"
  out=$(printf 'y\ny\ny\n' | ./20-rebuild-index.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$out" "env sed -i"
}


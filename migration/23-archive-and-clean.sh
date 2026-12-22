#!/usr/bin/env bash
# Step 23: archive the migration's files (password protected), then delete what the migration left behind (HAI-1309).
#   23-archive-and-clean.sh [settings-file]
# Order: (1) the source logs/ (export-side report CSVs) streamed through this machine into
# <TARGET_SERVER_DIR>/source-logs, (2) the reports for the site team (invalid-identifiers, visits-before-birthdate,
# source-data-fixes, source-data-review, encounters-outside-visit; copied to $WORKDIR/reports-for-site) must have been
# shared with the team on the ground, (3) 7z archive on the target of exports, logs, source-logs and mappings (7z asks
# for the password itself on the server's terminal), copied to $WORKDIR/archive, (4) archive copied to the backup location,
# (5) confirmed deletions.
# Runs in both modes: everything deleted is a file under *_SERVER_DIR or the laptop work dir. The archive is kept.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$here/lib.sh"
load_settings "${1:-}"
step_header 23 "archive and clean"
require_settings SOURCE_SERVER_DIR TARGET_SERVER_DIR SOURCE_NAME

for d in "$SOURCE_SERVER_DIR" "$TARGET_SERVER_DIR"; do
  case "$d" in /|//*|"") echo "Refusing: server dir '$d' is empty or /" >&2; exit 2 ;; esac
  case "${d%/}" in "") echo "Refusing: server dir '$d' is /" >&2; exit 2 ;; esac
done
sdir=${SOURCE_SERVER_DIR%/}; tdir=${TARGET_SERVER_DIR%/}
is_yes() { case "$1" in y|Y|yes|YES|Yes) return 0 ;; esac; return 1; }

archive="$tdir/$SOURCE_NAME-exports-$(date +%Y%m%d).7z"
if remote_test tgt "test -e $(printf '%q' "$archive")"; then
  echo "Refusing: $archive already exists on the target (7z would update it, possibly under a different password). Move or remove it first." >&2
  exit 2
fi

q_tdir=$(printf '%q' "$tdir"); q_slogs=$(printf '%q' "$sdir/logs")
echo "--- source logs (export report CSVs) into $tdir/source-logs, so they go into the archive ---"
if remote_test src "[ -d $q_slogs ]"; then
  src_cmd="tar c -C $q_slogs ."
  tgt_cmd="mkdir -p $q_tdir/source-logs && tar x -C $q_tdir/source-logs"
  _dim "[source cmd] $src_cmd"
  _dim "[target cmd] $tgt_cmd"
  confirm "copy the source logs to $tdir/source-logs on the TARGET server"
  pipe_src_to_tgt "$src_cmd" "$tgt_cmd"
else
  echo "There is no logs folder on the source ($sdir/logs); nothing to copy."
fi

# The reports the site team follows up on (wiki 47 named only invalid-identifiers): import side in logs/, export side
# in source-logs/ (copied above). Row counts only.
# They are copied to this machine (WORKDIR/reports-for-site, private to you), from where they are shared (HAI-1327).
echo "--- reports for the team on the ground ---"
report_rows=$(run_on tgt "cd $q_tdir && for p in logs/invalid-identifiers logs/visits-before-birthdate source-logs/source-data-fixes source-logs/source-data-review source-logs/encounters-outside-visit; do found=; for f in \$p*.csv; do [ -f \"\$f\" ] || continue; found=1; n=\$(wc -l < \"\$f\"); echo \"\$f \$(( n > 0 ? n - 1 : 0 ))\"; done; [ -n \"\$found\" ] || echo \"\$p*.csv -\"; done")
reports_dir="$WORKDIR/reports-for-site"
mkdir -p "$reports_dir"
while read -r f n; do
  [ -n "$f" ] || continue
  if [ "$n" = - ]; then echo "  $tdir/$f: none"; continue; fi
  # </dev/null: ssh reads stdin, which here is the rest of report_rows; without it only the first report is copied.
  run_on tgt "cat $q_tdir/$(printf '%q' "$f")" </dev/null > "$reports_dir/$(basename "$f")"
  echo "  $reports_dir/$(basename "$f"): $n rows (from $tdir/$f)"
done <<<"$report_rows"
echo "The reports above are copied to $reports_dir on this machine (they hold patient identifiers)."
echo "Please share them with the team on the ground via the usual channels before continuing with the archive."
a=$(ask "Shared, continue with the archive? [y/N]")
is_yes "$a" || { echo "Not confirmed, stopping before the archive and before anything is deleted." >&2; exit 1; }

# 20's list of mapped users retired on the target is on this machine: copy it into the target's logs/ so it is archived.
retired_list="$WORKDIR/logs/mapped-users-retired-on-target-$SOURCE_NAME.csv"
if [ -f "$retired_list" ]; then
  dest="$tdir/logs/$(basename "$retired_list")"
  _dim "[target cmd] cat > $(printf '%q' "$dest") (from $retired_list)"
  confirm "copy $retired_list into $tdir/logs on the TARGET server, for the archive"
  run_on tgt "mkdir -p $q_tdir/logs && umask 077 && cat > $(printf '%q' "$dest")" < "$retired_list"
fi

# What goes in the archive: the folders that exist (7z stops on a missing one).
items=$(run_on tgt "cd $q_tdir && for d in exports logs source-logs mappings; do [ -e \$d ] && echo \$d; done; true" | tr '\n' ' ')
items=${items% }
case " $items " in *" exports "*) ;; *) echo "Refusing: there is no $tdir/exports on the target to archive." >&2; exit 2 ;; esac
cmd="cd $q_tdir && 7z a -p -mhe=on $(printf '%q' "$archive") $items"
_dim "[target cmd, interactive] $cmd"
confirm "create the encrypted archive on the TARGET server (7z asks for the password on the server's terminal)"
run_on_tty tgt "$cmd"
echo "Archive on the target server:"
run_on tgt "ls -l $(printf '%q' "$archive")"
# A copy on this machine, to upload to the Azure backup from here (HAI-1327). The archive is encrypted.
archive_dir="$WORKDIR/archive"; local_archive="$archive_dir/$(basename "$archive")"
mkdir -p "$archive_dir"
echo "Copying it to $local_archive ..."
run_with_progress "archive copy" run_on tgt "cat $(printf '%q' "$archive")" > "$local_archive"
remote_size=$(run_on tgt "wc -c < $(printf '%q' "$archive")" | tr -d ' ')
local_size=$(wc -c < "$local_archive" | tr -d ' ')
if [ "$remote_size" != "$local_size" ]; then
  echo "The copy on this machine has $local_size bytes, the archive on the target $remote_size: copy it again by hand, or upload the one on the target." >&2
else
  echo "Copied: $local_archive ($local_size bytes, same as on the target)."
fi
echo "Reminder: copy it to the Azure backup (from $archive_dir or from the target), and use the default backup password for database backups [46.2-46.3]"
a=$(ask "Has the archive been copied to the backup location? [y/N]")
is_yes "$a" || { echo "Not confirmed, stopping before anything is deleted." >&2; exit 1; }

echo "--- deletions ---"
tgt_work_write "cd $(printf '%q' "$tdir") && rm -rf exports logs source-logs repo/src/.env files-*.zip mappings patients-failed-pass1"
src_work_write "cd $(printf '%q' "$sdir") && rm -rf exports logs files-*.zip repo/src/.env lists"
echo "Laptop: $WORKDIR/lists and $WORKDIR/mappings (mappings hold usernames)"
confirm "delete $WORKDIR/lists and $WORKDIR/mappings on this machine"
rm -rf "${WORKDIR:?}/lists" "${WORKDIR:?}/mappings"

echo
echo "Migration steps complete."
echo "The archive $archive is kept on the target ($items)."
echo
echo "Left on this laptop:"
echo "  $WORKDIR/reports-for-site (patient identifiers)"
echo "  $WORKDIR/archive (the encrypted archive)"
echo "  $WORKDIR/logs"
echo "  $WORKDIR/counts"
echo "  $WORKDIR/target-users-before-import.txt"
echo "  the settings file: ${1:-${MIGRATION_ENV:-}}"
echo "The logs contain patient identifiers and usernames - delete them or keep them protected."

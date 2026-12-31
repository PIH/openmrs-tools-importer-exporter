#!/usr/bin/env python3
"""fix-user-mappings (HAI-1349): fix users the site merges mapped to a ZL Central account by username.

Reads the reviewed CSVs of each merge (settings file), checks them against the ZL Central database, then runs
each group's fix in its own transaction: rolled back (dry run, the default) or committed (--apply). Output goes
to files (mode 600) in --out; the screen shows counts only, never usernames or passwords.

--verify checks an applied run instead (read-only) and writes fix-verify-<time>.csv.

Every change is logged row by row in the table fix_user_mappings_log (run id: the time stamp, plus the site with
--site), in the same transaction; after an --apply the run's log goes to fix-log-<time>.csv (secrets redacted) and
its undo script to fix-undo-<time>.sql. --write-undo RUN_ID writes both again for an earlier run (read-only).

--lock-users retires every active user except the acting user, ccIntegrationUser and the --keep names, before the
fix; --unlock-users brings exactly those back afterwards (both need --confirm-db; counts only on screen).

Exit codes: 0 done, 1 problems found (nothing changed), clinical provider references left on the wrong provider
(CLINLEFT; the run still finished every group) or a --verify check failed, 2 bad command line or wrong
--confirm-db, 3 the mysql command failed part way (groups that finished are committed; see the problems file),
4 database or unexpected error.
"""
import argparse
import csv
import os
import sys
import time
import traceback
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import actions
import changelog
import checks
import db
import inputs
import lock
import verify
from lock import LOCK_REASON   # while users carry this retire_reason, new accounts are created with it too


VERIFY_COLUMNS = ['site', 'username', 'check', 'ok', 'detail']
PLAN_COLUMNS = ['site', 'username', 'case', 'group', 'table', 'column', 'source', 'rows']
# summary kinds: (name, table, column); anything else that moved `creator` is 'other'
KINDS = [('patients', 'patient', 'creator'), ('visits', 'visit', 'creator'),
         ('encounters', 'encounter', 'creator'), ('encounter_providers', 'encounter_provider', 'provider_id'),
         ('obs', 'obs', 'creator'), ('orders', 'orders', 'creator'),
         ('medication_dispenses', 'medication_dispense', 'creator'),
         ('program_enrollments', 'patient_program', 'creator')]
KIND_NAMES = [k[0] for k in KINDS] + ['other']
REPORT_ITEMS = {'SKIP': 'skipped_column', 'NODATE': 'nodate_column', 'NOFK': 'nofk_column'}
CASE2_NOTE = ('skipped (run without --include-case2); the ZL Central account stays reactivated (not retired) '
              'until this case 2 group runs')


class OutputExists(Exception):
    """An output file of this name exists already (files are never overwritten)."""


def _open(path: Path):
    """Create a new file, mode 600; never follows or overwrites an existing name."""
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise OutputExists(path.name)
    os.fchmod(fd, 0o600)
    return fd


def _write(path: Path, text: str):
    """Write a new file readable by its owner only."""
    with os.fdopen(_open(path), 'w', encoding='utf-8', newline='') as f:
        f.write(text)


def _csv(path: Path, header: List[str], rows: List[list], replace: bool = False):
    """A CSV with a BOM (utf-8-sig) so Excel reads accents right. replace: swap it in over an existing file
    atomically (write '<name>.tmp', fsync, os.replace), so the old file stays whole if anything fails."""
    target = path.with_name(path.name + '.tmp') if replace else path
    try:
        with os.fdopen(_open(target), 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        if replace:
            os.replace(str(target), str(path))
            dfd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    except BaseException:
        if replace:
            try:
                os.unlink(str(target))
            except OSError:
                pass
        raise


def _kind(table: str, column: str) -> Optional[str]:
    for name, t, c in KINDS:
        if (table, column) == (t, c):
            return name
    return 'other' if column == 'creator' else None


def _is_case2(group: inputs.Group) -> bool:
    return any(r.case == '2' for r in group.rows)


def _label(plan: actions.GroupPlan, row: inputs.Row) -> str:
    return plan.key if row is plan.group.owner else actions.row_label(plan.key, row)


def plan_lines(plans, counts) -> List[list]:
    """The plan / changes CSV rows: site, username, case, group, table, column, source, rows."""
    out = []
    for plan in plans:
        for row in plan.rows:
            for table, column, source, n in counts.get(_label(plan, row), []):
                out.append([row.site, row.username, row.case, plan.key, table, column, source, n])
    return out


def summary_rows(plans, counts, details: Optional[actions.Details] = None) -> List[list]:
    """One line per row: site, username, case, then per kind <kind>_export and <kind>_since_merge (case 2 only),
    then the EP_REPORTS counts (EPCHANGED, EPAMBIG, EPLATE), then per CLINICAL_LEFT column the row's export entries still
    on the wrong provider after its moves (blank when the run reported none, e.g. the column is not in the schema),
    then log_rows: the change log rows written under the row's label (the account changes are under the owner's).
    details: parse_details of the run. Case 2 rows first."""
    details = details or actions.Details({}, {}, {})
    out = []
    for plan in plans:
        for row in plan.rows:
            label = _label(plan, row)
            left = {(t, c): n for t, c, n in details.clinical_left.get(label, [])}
            export, since = Counter(), Counter()
            for table, column, source, n in counts.get(_label(plan, row), []):
                kind = _kind(table, column)
                if kind and source == 'export':
                    export[kind] += n
                elif kind and source == 'since-merge':
                    since[kind] += n
            line = [row.site, row.username, row.case]
            for k in KIND_NAMES:
                line += [export[k], since[k] if row.case == '2' else '']
            line += [details.ep_changed.get(label, ''), details.ep_ambiguous.get(label, ''),
                     details.ep_late.get(label, '')]
            line += [left.get(tc, '') for tc in actions.CLINICAL_COLUMNS]
            line.append(details.log_rows.get(label, 0))
            out.append(line)
    out.sort(key=lambda l: l[2] != '2')   # stable: case 2 first
    return out


# CLINLEFT per actions.CLINICAL_COLUMNS: the clinical provider references of the row's site export still on the
# wrong provider after the run (should be 0)
CLINICAL_LEFT = ['clinical_left_encounter_provider', 'clinical_left_orderer', 'clinical_left_dispenser']
# EPCHANGED / EPAMBIG (actions.ep_report_sql): imported encounter provider rows voided on ZL Central since the
# merge (moved with their history), encounters with more than one matching provider row (all moved), and
# EPLATE (actions.ep_late_sql): export encounter providers left on P because their row is after the merge window
EP_REPORTS = ['encounter_providers_voided_since_merge', 'encounters_with_several_provider_rows',
              'encounter_providers_after_window']
# LOGROWS (actions.run_script): the change log rows the row's moves wrote (a dry run: would write)
SUMMARY_HEADER = (['site', 'username', 'case'] + [c for k in KIND_NAMES for c in (k + '_export', k + '_since_merge')]
                  + EP_REPORTS + CLINICAL_LEFT + ['log_rows'])


def _column_sums(summary: List[list], names: List[str]) -> Tuple[int, ...]:
    idx = [SUMMARY_HEADER.index(n) for n in names]
    return tuple(sum(l[i] for l in summary if l[i] != '') for i in idx)


def clinical_left_total(summary: List[list]) -> int:
    """The sum of the CLINICAL_LEFT columns of summary_rows."""
    return sum(_column_sums(summary, CLINICAL_LEFT))


def ep_report_totals(summary: List[list]) -> Tuple[int, ...]:
    """The sums of the EP_REPORTS columns of summary_rows."""
    return _column_sums(summary, EP_REPORTS)


def case2_rows(plans, states, details, skipped: List[inputs.Group]) -> List[list]:
    """The case 2 file: site, username, item, name, count; per case 2 group."""
    out = []
    for plan in plans:
        o = plan.group.owner
        if not _is_case2(plan.group):
            continue
        key = plan.key
        state = states[key]
        end = 'already_swapped' if state.swap_done else 'retired' if state.retired_before_merge else 'reset'
        out.append([o.site, o.username, 'end_state', end, ''])
        # count: the later site's entries excluded from the since-merge moves (records it imported under X / P)
        out += [[o.site, o.username, 'later_site', s, n] for s, n in details.later_sites.get(key, [])]
        out += [[o.site, o.username, 'encounter_location', name, n]
                for name, n in details.encounter_locations.get(key, [])]
        out += [[o.site, o.username, REPORT_ITEMS[tag], '%s.%s' % (table, column), n]
                for tag, table, column, n in details.reports.get(key, [])]
    for g in skipped:
        out.append([g.owner.site, g.owner.username, 'note', CASE2_NOTE, ''])
    return out


def account_status(mysql: db.Mysql, plans, done: List[str]) -> Dict[str, str]:
    """After a failed or interrupted --apply: per group key with passwords, 'committed' or 'not committed' from
    whether its new account (the owner's site user uuid; created in the same transaction as any reset) exists now.
    If the database cannot be asked, 'committed' for groups whose DONE line arrived and 'not confirmed' for the
    rest."""
    keys = [p.key for p in plans if p.passwords]
    if not keys:
        return {}
    try:
        rows = mysql.run("SELECT 'NEWACC', uuid FROM users WHERE uuid IN (%s);"
                         % ', '.join(actions._s(k) for k in keys))
    except (db.MysqlError, OSError):
        return {k: 'committed' if k in done else 'not confirmed' for k in keys}
    found = {(r[1] or '').lower() for r in rows if r and r[0] == 'NEWACC'}
    return {k: 'committed' if k in found else 'not committed' for k in keys}


def _print_summary(summary: List[list], plans, manual: int):
    """Per site and case: rows and totals per kind; retire rows (nothing moved) and manual rows on lines of their
    own. No usernames."""
    retire = sum(1 for l in summary if l[2] == 'retire')
    summary = [l for l in summary if l[2] != 'retire']
    groups = Counter((l[0], l[2]) for l in summary)
    keys: Dict[Tuple[str, str], set] = {}
    for plan in plans:
        for row in plan.rows:
            keys.setdefault((row.site, row.case), set()).add(plan.key)
    totals: Dict[Tuple[str, str], Counter] = {}
    for l in summary:
        t = totals.setdefault((l[0], l[2]), Counter())
        for i, k in enumerate(KIND_NAMES):
            t[k] += l[3 + 2 * i] + (l[4 + 2 * i] or 0)
    for (site, case), n in sorted(groups.items()):
        print('%s case %s: %d group(s), %d row(s); %s'
              % (site, case, len(keys.get((site, case), ())), n,
                 ', '.join('%s %d' % (k, totals[(site, case)][k]) for k in KIND_NAMES)))
    print('retire rows (X retired and wiped only, nothing moved): %d' % retire)
    print('manual rows (not touched): %d' % manual)


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description='Fix users wrongly mapped by username during site merges (HAI-1349).')
    ap.add_argument('--settings', required=True, type=Path)
    ap.add_argument('--mysql', required=True, help='command that runs mysql on the ZL Central database')
    ap.add_argument('--site', help='only this site (default: all, in merge order)')
    ap.add_argument('--apply', action='store_true', help='commit the changes (default: dry run, rolled back)')
    ap.add_argument('--confirm-db', help='database name; must equal the connected database (needed with --apply)')
    ap.add_argument('--include-case2', action='store_true', help='with --apply, also run case 2 groups')
    ap.add_argument('--verify', action='store_true',
                    help='check an applied run (read-only; honours --site; checks case 2 groups too)')
    ap.add_argument('--lock-users', action='store_true',
                    help='retire all users but the acting user, ccIntegrationUser and --keep names (needs --confirm-db)')
    ap.add_argument('--unlock-users', action='store_true',
                    help='un-retire the users that --lock-users retired (needs --confirm-db)')
    ap.add_argument('--keep', action='append', default=[], metavar='USER', help='with --lock-users: also stay active')
    ap.add_argument('--write-undo', metavar='RUN_ID',
                    help='write the change log CSV and undo script of an earlier --apply run again (read-only)')
    ap.add_argument('--out', type=Path, help='directory for the output files (default: the settings file\'s)')
    return ap


def main(argv=None) -> int:
    """Exit codes: 0 done, 1 problems found or clinical references left on the wrong provider (CLINLEFT or EPLATE), 2 usage / wrong --confirm-db, 3 failed part way (or interrupted),
    4 could not talk to the database, an output file exists, or an unexpected error (details in fix-error-<time>.txt)."""
    ap = _parser()
    args = ap.parse_args(argv)
    if args.apply and not args.confirm_db:
        ap.error('--apply needs --confirm-db <database name>')
    if args.verify and args.apply:
        ap.error('--verify and --apply do not go together')
    if args.lock_users or args.unlock_users:
        if args.lock_users and args.unlock_users:
            ap.error('--lock-users and --unlock-users do not go together')
        if not args.confirm_db:
            ap.error('--lock-users and --unlock-users need --confirm-db <database name>')
        if args.apply or args.verify or args.include_case2:
            ap.error('--lock-users and --unlock-users do not go with --apply, --verify or --include-case2')
        if args.unlock_users and args.keep:
            ap.error('--keep only goes with --lock-users')
    elif args.keep:
        ap.error('--keep only goes with --lock-users')
    if args.write_undo is not None:
        if args.apply or args.verify or args.include_case2 or args.lock_users or args.unlock_users:
            ap.error('--write-undo does not go with --apply, --verify, --include-case2 or --lock-users / --unlock-users')
        if not changelog.valid_run_id(args.write_undo):
            ap.error('--write-undo needs a run id as shown by the run (letters, digits, - and _, at most %d)'
                     % changelog.RUN_ID_MAX)
        if changelog.UNDO_MARK in args.write_undo:
            ap.error("--write-undo: %s is an undo's own run id (it contains %r); an undo is not undone by a script"
                     % (args.write_undo, changelog.UNDO_MARK))
    out_dir = args.out or args.settings.resolve().parent
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    state: Dict[str, bool] = {}
    try:
        return _run(ap, args, out_dir, stamp, state)
    except KeyboardInterrupt:
        if state.get('pending'):
            print('interrupted. The pending passwords file is kept (status pending, mode 600); '
                  'check the database for which groups committed.')
            return 3
        print('interrupted.')
        return 130
    except OutputExists as e:
        print('output file %s exists already and is never overwritten; wait a second or use --out '
              '(if this is an --apply run, check the database and the passwords file first)' % e)
        return 4
    except Exception as e:
        # the screen gets the redacted mysql message or the exception type; the traceback goes to a private file
        shown = e.message if isinstance(e, db.MysqlError) else type(e).__name__
        path = out_dir / ('fix-error-%s.txt' % stamp)
        try:
            _write(path, traceback.format_exc())
            where = ' See %s' % path.name
        except OSError:
            where = ''
        print('stopped: %s.%s' % (shown, where))
        return 4


def _run(ap, args, out_dir: Path, stamp: str, state: Dict[str, bool]) -> int:
    timings: Dict[str, float] = {}

    def phase(name, since):
        timings[name] = timings.get(name, 0.0) + time.time() - since
        return time.time()

    t = time.time()
    settings = inputs.load_settings(args.settings)
    if args.site is not None:
        args.site = args.site.strip().lower()
        if args.site not in settings.sites:
            ap.error('--site must be one of: %s' % ', '.join(settings.sites))
    if args.lock_users or args.unlock_users:
        return _lock(args, settings)
    out_dir.mkdir(parents=True, exist_ok=True)
    mid = '-%s' % args.site if args.site else ''
    run_id = stamp + mid   # the change log's run_id
    if not args.verify and not args.write_undo and not changelog.valid_run_id(run_id):
        ap.error('the run id %s would be longer than %d characters (site name too long)' % (run_id, changelog.RUN_ID_MAX))

    def name(kind: str, ext: str = 'csv', suffix: str = '') -> Path:
        if kind == 'passwords':
            return out_dir / ('new-passwords%s-%s.%s' % (mid, stamp, ext))
        return out_dir / ('fix-%s%s-%s%s.%s' % (kind, mid, stamp, suffix, ext))

    plan_stem = name('plan', 'csv').stem
    entries_name = '%s-entries.tsv' % plan_stem
    undo_names = (out_dir / ('fix-log-of-%s-%s.csv' % (args.write_undo, stamp)),
                  out_dir / ('fix-undo-of-%s-%s.sql' % (args.write_undo, stamp))) if args.write_undo else ()
    outputs = ([name('verify'), name('problems', 'txt')] if args.verify else list(undo_names) if args.write_undo else
               [name(k, e) for k, e in (('plan', 'csv'), ('plan', 'sql'), ('summary', 'csv'), ('case2', 'csv'),
                                        ('changes', 'csv'), ('passwords', 'csv'), ('problems', 'txt'),
                                        ('log', 'csv'), ('undo', 'sql'))]
               + [out_dir / entries_name])
    for existing in outputs:
        if existing.exists():
            raise OutputExists(existing.name)
    written: List[str] = []

    def write_csv(path, header, rows, replace=False):
        _csv(path, header, rows, replace)
        if path.name not in written:
            written.append(path.name)

    def write_text(path, text):
        _write(path, text)
        written.append(path.name)

    if args.write_undo:
        return _write_undo(args.write_undo, db.Mysql(args.mysql), args.confirm_db, settings.acting_user, undo_names,
                           write_csv, write_text, written)
    rows = [r for s in settings.sites.values() for r in inputs.load_rows(s)]
    problems = inputs.offline_problems(rows, settings)
    # every site provider mapped onto a row's P: the row's own (same person) or a problem; sets Row.other_providers
    problems += checks.provider_set_problems(rows, settings, site=args.site)
    groups = inputs.build_groups([r for r in rows if r.central_user_uuid], settings)
    mysql = db.Mysql(args.mysql)
    schema = db.discover_schema(mysql)
    print('connected database: %s' % schema.database)   # SELECT DATABASE(), shown before anything runs
    if args.confirm_db and args.confirm_db != schema.database:
        print('--confirm-db does not match the connected database; nothing was changed.')
        return 2
    if args.verify:
        return _verify(args, settings, groups, mysql, schema, problems, name, write_csv, write_text, written)
    if not problems:
        problems += checks.db_problems(groups, settings, mysql, site=args.site)
    t = phase('checks', t)
    if problems:
        write_text(name('problems', 'txt'), '\n'.join(problems) + '\n')
        print('%d problem(s) found; nothing was changed. See %s' % (len(problems), written[-1]))
        return 1

    locked = int(mysql.run("SELECT COUNT(*) FROM users WHERE retired=1 AND retire_reason='%s'"
                           % LOCK_REASON)[0][0]) > 0
    if locked:
        print('users are locked: new accounts are created locked')
    states, max_id = checks.load_state(groups, settings, mysql)
    selected = inputs.select_site(groups, args.site)
    skipped: List[inputs.Group] = []
    if args.apply and not args.include_case2:
        skipped = [g for g, _ in selected if _is_case2(g)]
        selected = [(g, r) for g, r in selected if not _is_case2(g)]
    t = phase('checks', t)
    sources = actions.entry_sources(selected, settings, states)
    entries = actions.collect_by_site(settings, sources)
    t = phase('reading exports', t)
    # case retire: refused if the export has records to move, X was not reactivated, or X logged in since the merge
    problems = checks.retire_problems(selected, settings, states, actions.row_record_counts(selected, entries))
    if problems:
        write_text(name('problems', 'txt'), '\n'.join(problems) + '\n')
        print('%d problem(s) found; nothing was changed. See %s' % (len(problems), written[-1]))
        return 1
    plans = actions.build_plans(selected, states, settings, schema, entries, max_id,
                                lock_reason=LOCK_REASON if locked else None, all_groups=groups)
    script = actions.run_script(plans, args.apply, run_id=run_id)
    sql_text = actions.run_script(plans, args.apply, entries_note=entries_name, run_id=run_id)
    print('run id: %s' % run_id)
    if args.apply and changelog.read_log(mysql, run_id):
        print('the change log already has run id %s; nothing was changed. Wait a second and run again.' % run_id)
        return 4
    pw_path = name('passwords')
    pw_header = ['username', 'temporary_password', 'status']
    if args.apply:
        # before the run: a password is never lost if the run or this program dies after a commit
        write_csv(pw_path, pw_header, [[u, p, 'pending'] for plan in plans for u, p in plan.passwords])
        state['pending'] = True
    t = time.time()
    error = None
    interrupted = False
    try:
        result = mysql.run(script)
    except db.MysqlError as e:
        error, result = e, e.rows
    except KeyboardInterrupt:
        interrupted, result = True, []
    t = phase('running the script', t)
    counts, done = actions.parse_counts(result)
    details = actions.parse_details(result)
    finished = [p for p in plans if p.key in set(done)]

    if args.apply:
        if error is None and not interrupted:
            status = {p.key: 'committed' for p in plans}
        else:
            # a DONE line can be lost after its COMMIT (connection dropped): ask the database which accounts exist
            status = account_status(mysql, plans, done)
        write_csv(pw_path, pw_header, [[u, p, status.get(plan.key, 'not confirmed')]
                                       for plan in plans for u, p in plan.passwords], replace=True)
        if not interrupted:
            write_csv(name('changes'), PLAN_COLUMNS, plan_lines(finished, counts))
        # the committed groups' log rows, also after a failure or an interrupt
        try:
            log_rows: Optional[List[changelog.LogRow]] = changelog.read_log(mysql, run_id)
            undo_schema = db.discover_schema(mysql)   # the foreign keys as they are now, for the undo's guards
        except (db.MysqlError, OSError):
            log_rows = None
        if log_rows is not None:
            write_csv(name('log'), changelog.LOG_COLUMNS, changelog.csv_rows(log_rows))
            write_text(name('undo', 'sql'), changelog.undo_sql(log_rows, run_id, undo_schema, settings.acting_user))
    write_text(out_dir / entries_name, ''.join(
        '%s\t%s\t%s\t%s\t%s\t%s\n' % (grp, e.table, '|'.join(e.key), e.column, e.site_value, e.date)
        for p in plans for grp, e in p.entries))
    write_text(name('plan', 'sql'), sql_text)
    write_csv(name('plan'), PLAN_COLUMNS, plan_lines(finished, counts))
    summary = summary_rows(finished, counts, details)
    write_csv(name('summary'), SUMMARY_HEADER, summary)
    c2 = case2_rows(finished, states, details, skipped)
    if c2:
        write_csv(name('case2'), ['site', 'username', 'item', 'name', 'count'], c2)
    if error is not None:
        write_text(name('problems', 'txt'), 'mysql failed: %s\n' % error.message)
    t = phase('writing files', t)

    if interrupted:
        print('interrupted. %s'
              % ('The passwords file says which new accounts exist now (committed / not committed / not confirmed).'
                 if args.apply else 'Nothing was committed (dry run).'))
    elif error is not None:
        print('mysql failed: %s' % error.message)
        print('%d group(s) %s, %d not' % (len(done), 'committed' if args.apply else 'finished (rolled back)',
                                          len(plans) - len(done)))
    else:
        print('%s: %d group(s) %s' % ('applied' if args.apply else 'dry run', len(done),
                                      'committed' if args.apply else 'rolled back'))
    _print_summary(summary, finished, sum(1 for r in rows if r.case == 'manual'))
    if skipped:
        print('%d case 2 group(s) skipped (use --include-case2 to run them)' % len(skipped))
    voided, several, late = ep_report_totals(summary)
    print('encounter providers: %d voided on ZL Central since the merge (moved with their history), '
          '%d encounter(s) with more than one matching provider row' % (voided, several))
    if not args.apply:
        print('change log: %d row(s) would be written (dry run, rolled back; run id %s)'
              % (sum(_column_sums(summary, ['log_rows'])), run_id))
    elif log_rows is None:
        print('change log: could not be read back; write the log CSV and undo script later with --write-undo %s'
              % run_id)
    else:
        print('change log: %d row(s) in %s, run id %s; undo script %s (do not share)'
              % (len(log_rows), changelog.LOG_TABLE, run_id, name('undo', 'sql').name))
    if args.apply and (error is not None or interrupted):
        print('the run stopped part way: groups may still commit after this (e.g. over ssh). Check again later and '
              'write the change log and undo script again from the database: --write-undo %s' % run_id)
    clinical_left = clinical_left_total(summary)
    if clinical_left:
        print('WARNING: %d clinical provider reference(s) from the site exports are still on the wrong provider '
              '(encounter provider, orderer or dispenser); see %s' % (clinical_left, name('summary').name))
    if late:
        # clinical too: an encounter provider of the export left on P (wrong merge_time or a slow import)
        i = SUMMARY_HEADER.index('encounter_providers_after_window')
        sites = sorted({l[0] for l in summary if l[i] not in ('', 0)}, key=list(settings.sites).index)
        print('WARNING: %d encounter provider(s) from the site exports are still on the wrong provider because their '
              'row was created after the merge window; check merge_time for %s and whether its import finished '
              'within 10 hours of it (see README)' % (late, ', '.join(sites)))
    print('files: %s' % ', '.join(written))
    for label, secs in timings.items():
        print('%s: %.1f s' % (label, secs))
    return 3 if error is not None or interrupted else 1 if clinical_left or late else 0


def _write_undo(run_id: str, mysql: db.Mysql, confirm_db: Optional[str], acting_user: str, paths, write_csv,
                write_text, written) -> int:
    """--write-undo: read-only; the run's log rows to the log CSV (redacted) and the undo script. Exit 1 if the
    run has no log rows."""
    database = mysql.run('SELECT DATABASE()')[0][0]
    print('connected database: %s' % database)
    if confirm_db and confirm_db != database:
        print('--confirm-db does not match the connected database; nothing was written.')
        return 2
    rows = changelog.read_log(mysql, run_id)
    if not rows:
        print('no change log rows for run id %s in %s' % (run_id, changelog.LOG_TABLE))
        return 1
    write_csv(paths[0], changelog.LOG_COLUMNS, changelog.csv_rows(rows))
    write_text(paths[1], changelog.undo_sql(rows, run_id, db.discover_schema(mysql), acting_user))
    print('change log: %d row(s) for run id %s; undo script %s (do not share)' % (len(rows), run_id, paths[1].name))
    print('files: %s' % ', '.join(written))
    return 0


def _lock(args, settings) -> int:
    """--lock-users / --unlock-users: counts only on screen, nothing is written to files."""
    mysql = db.Mysql(args.mysql)
    database = mysql.run('SELECT DATABASE()')[0][0]
    print('connected database: %s' % database)
    if args.confirm_db != database:
        print('--confirm-db does not match the connected database; nothing was changed.')
        return 2
    schema = db.discover_schema(mysql)   # the ON UPDATE CURRENT_TIMESTAMP columns of users stay as they are
    try:
        if args.unlock_users:
            print('%d user(s) unlocked' % lock.unlock_users(mysql, schema))
            return 0
        retired, left = lock.lock_users(mysql, settings.acting_user, args.keep, schema)
    except lock.LockError as e:
        print('nothing was changed: %s' % e)
        return 1
    print('%d user(s) locked; %d active user(s) left outside the keep list (expected 0)' % (retired, left))
    print('Restart OpenMRS now: retiring users does not end sessions that are already open.')
    return 0 if left == 0 else 1


def _verify(args, settings, groups, mysql, schema, problems, name, write_csv, write_text, written) -> int:
    """--verify: read-only checks of every selected row (a case 2 group not run yet shows 'case 2 not applied yet');
    writes fix-verify-<time>.csv; exit 1 if any check fails."""
    if not problems:
        # case 2 needs the later sites' mappings and exports, and refuses an X another merge reactivated (as
        # --apply's checks)
        problems = (problems + checks.later_site_problems(groups, settings, site=args.site)
                    + checks.reactivated_problems(groups, settings, site=args.site))
    if problems:
        write_text(name('problems', 'txt'), '\n'.join(problems) + '\n')
        print('%d problem(s) found in the input; nothing was checked. See %s' % (len(problems), written[-1]))
        return 1
    selected = inputs.select_site(groups, args.site)
    entries = actions.collect_by_site(settings, actions.entry_sources(selected, settings))
    retire = [(g, r) for g, r in selected if g.owner.case == 'retire']
    if retire:
        # refuse the same case retire input as --apply
        states, _ = checks.load_state([g for g, _ in retire], settings, mysql)
        problems = checks.retire_problems(retire, settings, states, actions.row_record_counts(retire, entries))
        if problems:
            write_text(name('problems', 'txt'), '\n'.join(problems) + '\n')
            print('%d problem(s) found in the input; nothing was checked. See %s' % (len(problems), written[-1]))
            return 1
    results = verify.verify(selected, settings, schema, entries, mysql, all_groups=groups)
    write_csv(name('verify'), VERIFY_COLUMNS,
              [[c.site, c.username, c.name, 'yes' if c.ok else 'no', c.detail] for c in results])
    failed = [c for c in results if not c.ok]
    print('verify: %d check(s) passed, %d failed (%d row(s))'
          % (len(results) - len(failed), len(failed), sum(len(r) for _, r in selected)))
    for check, n in sorted(Counter(c.name for c in failed).items()):
        print('  failed %s: %d' % (check, n))
    rows_with = lambda detail: len({(c.site, c.username) for c in results if c.detail == detail})
    if rows_with(verify.NOT_APPLIED):
        print('%d row(s): case 2 not applied yet' % rows_with(verify.NOT_APPLIED))
    if rows_with(verify.NO_ENTRIES):
        print('%d row(s) with no export entries (check the exports setting)' % rows_with(verify.NO_ENTRIES))
    print('files: %s' % ', '.join(written))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())

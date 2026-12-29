#!/usr/bin/env python3
"""fix-user-mappings (HAI-1349): fix users the site merges mapped to a ZL Central account by username.

Reads the reviewed CSVs of each merge (settings file), checks them against the ZL Central database, then runs
each group's fix in its own transaction: rolled back (dry run, the default) or committed (--apply). Output goes
to files (mode 600) in --out; the screen shows counts only, never usernames or passwords.

Exit codes: 0 done, 1 problems found (nothing changed), 2 bad command line or wrong --confirm-db,
3 the mysql command failed part way (groups that finished are committed; see the problems file).
"""
import argparse
import csv
import os
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import actions
import checks
import db
import inputs

# Task 12's lock: while users carry this retire_reason, new accounts are created with it too.
LOCK_REASON = 'Temp - HAI-1349 user fix'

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


def _write(path: Path, text: str):
    """Write a file readable by its owner only."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)


def _csv(path: Path, header: List[str], rows: List[list]):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
        os.fchmod(f.fileno(), 0o600)
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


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


def summary_rows(plans, counts) -> List[list]:
    """One line per row: site, username, case, then per kind <kind>_export and <kind>_since_merge (case 2 only).
    Case 2 rows first."""
    out = []
    for plan in plans:
        for row in plan.rows:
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
            out.append(line)
    out.sort(key=lambda l: l[2] != '2')   # stable: case 2 first
    return out


SUMMARY_HEADER = ['site', 'username', 'case'] + [c for k in KIND_NAMES for c in (k + '_export', k + '_since_merge')]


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
        out += [[o.site, o.username, 'later_site', s, ''] for s in details.later_sites.get(key, [])]
        out += [[o.site, o.username, 'encounter_location', name, n]
                for name, n in details.encounter_locations.get(key, [])]
        out += [[o.site, o.username, REPORT_ITEMS[tag], '%s.%s' % (table, column), n]
                for tag, table, column, n in details.reports.get(key, [])]
    for g in skipped:
        out.append([g.owner.site, g.owner.username, 'note', CASE2_NOTE, ''])
    return out


def _print_summary(summary: List[list], manual: int):
    """Per site and case: rows and totals per kind. No usernames."""
    groups = Counter((l[0], l[2]) for l in summary)
    totals: Dict[Tuple[str, str], Counter] = {}
    for l in summary:
        t = totals.setdefault((l[0], l[2]), Counter())
        for i, k in enumerate(KIND_NAMES):
            t[k] += l[3 + 2 * i] + (l[4 + 2 * i] or 0)
    for (site, case), n in sorted(groups.items()):
        print('%s case %s: %d row(s); %s' % (site, case, n, ', '.join('%s %d' % (k, totals[(site, case)][k])
                                                                      for k in KIND_NAMES)))
    print('manual rows (not touched): %d' % manual)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Fix users wrongly mapped by username during site merges (HAI-1349).')
    ap.add_argument('--settings', required=True, type=Path)
    ap.add_argument('--mysql', required=True, help='command that runs mysql on the ZL Central database')
    ap.add_argument('--site', help='only this site (default: all, in merge order)')
    ap.add_argument('--apply', action='store_true', help='commit the changes (default: dry run, rolled back)')
    ap.add_argument('--confirm-db', help='database name; must equal the connected database with --apply')
    ap.add_argument('--include-case2', action='store_true', help='with --apply, also run case 2 groups')
    ap.add_argument('--verify', action='store_true', help='check an applied run (not built yet)')
    ap.add_argument('--out', type=Path, help='directory for the output files (default: the settings file\'s)')
    args = ap.parse_args(argv)
    if args.apply and not args.confirm_db:
        ap.error('--apply needs --confirm-db <database name>')
    if args.verify:
        ap.error('--verify is not built yet')
    t0 = time.time()
    timings: Dict[str, float] = {}

    def phase(name, since):
        timings[name] = timings.get(name, 0.0) + time.time() - since
        return time.time()

    settings = inputs.load_settings(args.settings)
    if args.site is not None:
        args.site = args.site.strip().lower()
        if args.site not in settings.sites:
            ap.error('--site must be one of: %s' % ', '.join(settings.sites))
    out_dir = args.out or args.settings.resolve().parent
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    mid = '-%s' % args.site if args.site else ''

    def name(kind: str, ext: str = 'csv', suffix: str = '') -> Path:
        return out_dir / ('fix-%s%s-%s%s.%s' % (kind, mid, stamp, suffix, ext) if kind != 'passwords'
                          else 'new-passwords%s-%s.%s' % (mid, stamp, ext))

    written: List[str] = []

    def write_csv(path, header, rows):
        _csv(path, header, rows)
        written.append(path.name)

    def write_text(path, text):
        _write(path, text)
        written.append(path.name)

    rows = [r for s in settings.sites.values() for r in inputs.load_rows(s)]
    problems = inputs.offline_problems(rows, settings)
    groups = inputs.build_groups([r for r in rows if r.central_user_uuid], settings)
    mysql = db.Mysql(args.mysql)
    schema = db.discover_schema(mysql)
    if args.apply and args.confirm_db != schema.database:
        print('--confirm-db does not match the connected database; nothing was changed.')
        return 2
    if not problems:
        problems += checks.db_problems(groups, settings, mysql, site=args.site)
    t = phase('checks', t0)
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
    plans = actions.build_plans(selected, states, settings, schema, entries, max_id,
                                lock_reason=LOCK_REASON if locked else None, all_groups=groups)
    plan_stem = name('plan', 'csv').stem
    entries_name = '%s-entries.tsv' % plan_stem
    script = actions.run_script(plans, args.apply)
    sql_text = actions.run_script(plans, args.apply, entries_note=entries_name)
    t = time.time()
    error = None
    try:
        result = mysql.run(script)
    except db.MysqlError as e:
        error, result = e, e.rows
    t = phase('running the script', t)
    counts, done = actions.parse_counts(result)
    details = actions.parse_details(result)
    finished = [p for p in plans if p.key in set(done)]

    write_text(out_dir / entries_name, ''.join(
        '%s\t%s\t%s\t%s\t%s\t%s\n' % (grp, e.table, '|'.join(e.key), e.column, e.site_value, e.date)
        for p in plans for grp, e in p.entries))
    written.append(entries_name)
    write_text(name('plan', 'sql'), sql_text)
    write_csv(name('plan'), PLAN_COLUMNS, plan_lines(finished, counts))
    summary = summary_rows(finished, counts)
    write_csv(name('summary'), SUMMARY_HEADER, summary)
    c2 = case2_rows(finished, states, details, skipped)
    if c2:
        write_csv(name('case2'), ['site', 'username', 'item', 'name', 'count'], c2)
    if args.apply:
        write_csv(name('changes'), PLAN_COLUMNS, plan_lines(finished, counts))
        pw = [list(p) for plan in finished for p in plan.passwords]
        write_csv(name('passwords'), ['username', 'temporary_password'], pw)
    if error is not None:
        write_text(name('problems', 'txt'), 'mysql failed: %s\n' % error.message)
    t = phase('writing files', t)

    if error is not None:
        print('mysql failed: %s' % error.message)
        print('%d group(s) %s, %d not' % (len(done), 'committed' if args.apply else 'finished (rolled back)',
                                          len(plans) - len(done)))
    else:
        print('%s: %d group(s) %s' % ('applied' if args.apply else 'dry run', len(done),
                                      'committed' if args.apply else 'rolled back'))
    _print_summary(summary, sum(1 for r in rows if r.case == 'manual'))
    if skipped:
        print('%d case 2 group(s) skipped (use --include-case2 to run them)' % len(skipped))
    print('files: %s' % ', '.join(written))
    for label, secs in timings.items():
        print('%s: %.1f s' % (label, secs))
    return 3 if error is not None else 0


if __name__ == '__main__':
    sys.exit(main())

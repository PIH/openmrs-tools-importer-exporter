#!/usr/bin/env python3
"""Rebuilds the user and provider mapping files of a merge whose mapping files are lost (Cange, HAI-1348).

The merge mapped by username only, and the importer moved every mapped user and provider export to
mapped_to_existing/. So each <uuid>_user.json there was mapped to the target user with the same username, compared
the way MySQL compares (case-insensitive, trailing spaces ignored); each <uuid>_provider.json there was mapped to the
provider of that target user's person. Writes user_mappings.csv and provider_mappings.csv in the importer's format
('<source-uuid> <label>,<target-uuid>') for check_user_mappings.py, and lists what it could not rebuild in
rebuild-problems.csv. Prints counts only: the files hold staff usernames.

    ./rebuild_mappings.py --mapped-dir <archive>/exports/mapped_to_existing --target target-users.tsv --out-dir <dir>
"""
import argparse
import csv
import json
import os
import sys
from collections import Counter
from pathlib import Path

from check_user_mappings import load_target


def norm_username(u):
    return (u or '').rstrip().lower()


def write_private(path, lines):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.writelines(line + '\n' for line in lines)


def rebuild(mapped_dir, target_users, target_providers):
    """Returns (user lines, provider lines, problems [(kind, source uuid, label, problem)])."""
    by_username = {}
    for u in target_users.values():
        by_username.setdefault(norm_username(u['username']), []).append(u)
    providers_by_person = {}
    for p in target_providers.values():
        if p.get('person_uuid'):
            providers_by_person.setdefault(p['person_uuid'], []).append(p)

    user_lines, provider_lines, problems = [], [], []
    mapped_person = {}  # source person uuid -> (label, target user)
    for path in sorted(Path(mapped_dir).glob('*_user.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        uuid, username = data.get('uuid'), data.get('username') or ''
        matches = by_username.get(norm_username(username), []) if username.strip() else []
        if len(matches) != 1:
            problems.append(('user', uuid, username,
                             'no target user with this username' if not matches else 'several target users'))
            continue
        user_lines.append(f'{uuid} {username},{matches[0]["uuid"]}')
        if (data.get('person') or {}).get('uuid'):
            mapped_person[data['person']['uuid']] = (username, matches[0])

    for path in sorted(Path(mapped_dir).glob('*_provider.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        uuid = data.get('uuid')
        person_uuid = (data.get('person') or {}).get('uuid')
        if person_uuid not in mapped_person:
            problems.append(('provider', uuid, data.get('identifier') or '', 'its person has no rebuilt user mapping'))
            continue
        label, tgt_user = mapped_person[person_uuid]
        candidates = providers_by_person.get(tgt_user['person_uuid'], [])
        if len(candidates) != 1:
            problems.append(('provider', uuid, label, 'target user has no provider' if not candidates
                             else f'target user has {len(candidates)} providers'))
            continue
        provider_lines.append(f'{uuid} {label},{candidates[0]["uuid"]}')
    return user_lines, provider_lines, problems


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('--mapped-dir', required=True, help="the merge's exports/mapped_to_existing directory")
    p.add_argument('--target', required=True, help='output of target-users.sql (mysql -N -B)')
    p.add_argument('--out-dir', required=True, help='where to write the rebuilt files')
    a = p.parse_args(argv)
    if not Path(a.mapped_dir).is_dir():
        sys.exit(f'{a.mapped_dir}: not a directory')

    users, providers, _meta = load_target(a.target)
    user_lines, provider_lines, problems = rebuild(a.mapped_dir, users, providers)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    write_private(out / 'user_mappings.csv', user_lines)
    write_private(out / 'provider_mappings.csv', provider_lines)
    fd = os.open(out / 'rebuild-problems.csv', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['kind', 'source_uuid', 'label', 'problem'])
        w.writerows(problems)

    n_users = len(list(Path(a.mapped_dir).glob('*_user.json')))
    n_provs = len(list(Path(a.mapped_dir).glob('*_provider.json')))
    print(f'users: {len(user_lines)} of {n_users} rebuilt; providers: {len(provider_lines)} of {n_provs} rebuilt')
    for (kind, problem), n in sorted(Counter((k, pr) for k, _u, _l, pr in problems).items()):
        print(f'  {kind} not rebuilt ({problem}): {n}')
    print(f'Files in {out}: user_mappings.csv, provider_mappings.csv, rebuild-problems.csv (staff usernames: keep local)')
    return 0


if __name__ == '__main__':
    sys.exit(main())

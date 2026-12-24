#!/usr/bin/env python3
"""Find users/providers that a site merge mapped onto the wrong existing ZL Central account (HAI-1348).

For every line of a merge's user and provider mapping files, compares the source record (its
mapped_to_existing/<uuid>_user.json or _provider.json export) with the target record (from target-users.sql)
and writes a review CSV. Only counts go to the screen: the CSV holds staff names and emails, keep it local.

See README.md.
"""
import argparse
import csv
import difflib
import html
import json
import os
import sys
import unicodedata
from collections import Counter
from pathlib import Path

# Most severe first: the order of the review CSV.
VERDICTS = ['MISMATCH', 'CHECK', 'UNKNOWN', 'NO_SOURCE_FILE', 'NO_TARGET', 'LIKELY', 'SYSTEM', 'OK']

SYSTEM_USERNAMES = {'admin', 'daemon', 'scheduler', 'system', 'unknown', 'unknownprovider'}
SYSTEM_NAME_WORDS = {'unknown', 'super user', 'superuser', 'admin', 'administrator', 'daemon', 'system'}


# ---------------------------------------------------------------- inputs

def load_mapping_file(path):
    """Reads an importer mapping file ('<source-uuid> <label>,<target-uuid>'), the way loadMappingFile does:
    the key and value are the first word before and after the first comma. Returns [(source, label, target)]."""
    rows = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or ',' not in line:
                continue
            key, value = [part.strip() for part in line.split(',', 2)[:2]]
            if not key or not value:
                continue
            key_parts = key.split(' ', 1)
            rows.append((key_parts[0], key_parts[1].strip() if len(key_parts) > 1 else '', value.split(' ')[0]))
    return rows


def index_export_files(export_dirs):
    """Maps '<uuid>_user.json' / '<uuid>_provider.json' file names to paths, searching the directories
    recursively. A copy under a mapped_to_existing directory wins over any other copy."""
    found = {}
    for d in export_dirs:
        for root, _dirs, files in os.walk(d):
            preferred = 'mapped_to_existing' in Path(root).parts
            for name in files:
                if name.endswith('_user.json') or name.endswith('_provider.json'):
                    if name not in found or (preferred and not found[name][1]):
                        found[name] = (os.path.join(root, name), preferred)
    return {name: path for name, (path, _p) in found.items()}


_BATCH_ESCAPES = {'t': '\t', 'n': '\n', '\\': '\\', '0': '\0', 'b': '\b', 'r': '\r'}


def _unbatch(value):
    """Undoes mysql -B: NULL -> None, \\t \\n \\\\ ... -> the characters."""
    if value == 'NULL':
        return None
    if '\\' not in value:
        return value
    out, i = [], 0
    while i < len(value):
        ch = value[i]
        if ch == '\\' and i + 1 < len(value):
            out.append(_BATCH_ESCAPES.get(value[i + 1], value[i + 1]))
            i += 2
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


TARGET_ROW_WIDTH = {'U': 7, 'P': 7, 'N': 6}


def load_target(path):
    """Reads target-users.sql output (mysql -N -B). Returns ({user uuid: rec}, {provider uuid: rec}) with the
    fields target_record expects."""
    users, providers, names, user_by_person = {}, {}, {}, {}
    with open(path, encoding='utf-8') as f:
        for n, line in enumerate(f, 1):
            line = line.rstrip('\n')
            if not line:
                continue
            cols = [_unbatch(v) for v in line.split('\t')]
            if cols[0] not in TARGET_ROW_WIDTH or len(cols) != TARGET_ROW_WIDTH[cols[0]]:
                sys.exit(f'{path}:{n}: not a row of target-users.sql; run it with mysql -N -B (see README.md)')
            if cols[0] == 'U':
                _, uuid, username, email, retired, person_uuid, gender = cols
                users[uuid] = {'kind': 'user', 'uuid': uuid, 'username': username, 'email': email,
                               'retired': retired, 'person_uuid': person_uuid, 'gender': gender}
                if person_uuid:
                    user_by_person.setdefault(person_uuid, []).append(users[uuid])
            elif cols[0] == 'P':
                _, uuid, identifier, pname, retired, person_uuid, gender = cols
                providers[uuid] = {'kind': 'provider', 'uuid': uuid, 'identifier': identifier,
                                   'provider_name': pname, 'retired': retired, 'person_uuid': person_uuid,
                                   'gender': gender}
            else:
                _, person_uuid, given, middle, family, family2 = cols
                names.setdefault(person_uuid, []).append(
                    {'given': given, 'middle': middle, 'family': family, 'family2': family2})
    ids_by_person = {}
    for pr in providers.values():
        if pr['person_uuid'] and pr['identifier']:
            ids_by_person.setdefault(pr['person_uuid'], []).append(pr['identifier'])
    for u in users.values():
        u['names'] = names.get(u['person_uuid'], [])
        u['provider_ids'] = ids_by_person.get(u['person_uuid'], [])
    for pr in providers.values():
        same_person = user_by_person.get(pr['person_uuid'], []) if pr['person_uuid'] else []
        pr['names'] = names.get(pr['person_uuid'], []) if pr['person_uuid'] else []
        pr['usernames'] = [u['username'] for u in same_person if u['username']]
        pr['emails'] = [u['email'] for u in same_person if u['email']]
    return users, providers


def _names_from_rest_person(person):
    return [{'given': n.get('givenName'), 'middle': n.get('middleName'),
             'family': n.get('familyName'), 'family2': n.get('familyName2')}
            for n in (person or {}).get('names') or []]


def source_record(kind, data):
    """The fields we compare, from a REST export (USER_CUSTOM_REP / PROVIDER_CUSTOM_REP)."""
    person = data.get('person') or {}
    rec = {'uuid': data.get('uuid'), 'person_uuid': person.get('uuid'), 'gender': person.get('gender'),
           'names': _names_from_rest_person(person)}
    if kind == 'user':
        rec.update(username=data.get('username'), emails=[data.get('email')] if data.get('email') else [],
                   provider_ids=[])
    else:
        rec.update(username='', emails=[], provider_ids=[data['identifier']] if data.get('identifier') else [],
                   provider_name=data.get('name'))
    return rec


def target_record(kind, rec):
    out = {'uuid': rec.get('uuid'), 'person_uuid': rec.get('person_uuid'), 'gender': rec.get('gender'),
           'names': rec.get('names') or [], 'retired': rec.get('retired')}
    if kind == 'user':
        out.update(username=rec.get('username') or '', emails=[rec['email']] if rec.get('email') else [],
                   provider_ids=rec.get('provider_ids') or [])
    else:
        out.update(username=','.join(u for u in rec.get('usernames') or [] if u), emails=rec.get('emails') or [],
                   provider_ids=[rec['identifier']] if rec.get('identifier') else [],
                   provider_name=rec.get('provider_name'))
    return out


# ---------------------------------------------------------------- comparison

def norm_tokens(s):
    """'Marie-Carmèle  &amp; X' -> ['marie', 'carmele', 'x']: entities decoded, accents and case dropped."""
    if not s:
        return []
    s = unicodedata.normalize('NFKD', html.unescape(str(s)))
    s = ''.join(c for c in s if not unicodedata.combining(c)).lower()
    s = ''.join(c if c.isalpha() else ' ' for c in s)
    return s.split()


def name_parts(name):
    return (norm_tokens(name.get('given')) + norm_tokens(name.get('middle')),
            norm_tokens(name.get('family')) + norm_tokens(name.get('family2')))


# Results of comparing one part (given or family), best first.
PART_RANK = {'same': 5, 'partial': 4, 'close': 4, 'initial': 2, 'different': 0}


def compare_part(a, b):
    """Compares two token lists. 'same': equal; 'partial': one's words are all in the other ('marie carmele' vs
    'carmele'); 'close': a likely typo; 'initial': an initial or short form that fits ('r' or 'ray' vs 'raymond');
    'different': none of these. A shared word alone is not enough ('jean robert' vs 'jean claude' is different).
    None when one side is empty."""
    if not a or not b:
        return None
    if a == b:
        return 'same'
    sa, sb = set(a), set(b)
    if sa <= sb or sb <= sa:
        return 'partial'
    if difflib.SequenceMatcher(None, ' '.join(a), ' '.join(b)).ratio() >= 0.85:
        return 'close'
    short, long_ = (a, b) if len(''.join(a)) <= len(''.join(b)) else (b, a)
    if len(short) == 1 and (len(short[0]) == 1 or (len(short[0]) >= 3 and long_[0].startswith(short[0]))) \
            and long_[0].startswith(short[0]):
        return 'initial'
    return 'different'


def compare_one_name(src, tgt):
    """Returns (given result, family result), also trying given and family swapped."""
    sg, sf = name_parts(src)
    tg, tf = name_parts(tgt)
    straight = (compare_part(sg, tg), compare_part(sf, tf))
    swapped = (compare_part(sg, tf), compare_part(sf, tg))
    score = lambda r: sum(PART_RANK.get(x, 1) for x in r)  # noqa: E731 (missing counts a little above different)
    if score(swapped) > score(straight) and all(x in ('same', 'partial') for x in swapped):
        return swapped
    return straight


def compare_names(src_names, tgt_names):
    """Best result over every pair of names: 'same', 'similar', 'weak', 'family-changed' (given names agree, family
    names differ: maybe a name change such as marriage), 'different' or 'missing'."""
    best, best_score = 'missing', -1
    for s in src_names:
        for t in tgt_names:
            g, f = compare_one_name(s, t)
            if g is None and f is None:
                continue
            parts = [x for x in (g, f) if x is not None]
            if g in ('same', 'partial', 'close') and f == 'different':
                verdict, score = 'family-changed', 1
            elif 'different' in parts:
                verdict, score = 'different', 0
            elif len(parts) == 2 and parts == ['same', 'same']:
                verdict, score = 'same', 4
            elif all(x in ('same', 'partial', 'close') for x in parts):
                # one part missing on a side counts as similar at most
                verdict, score = 'similar', 3
            else:
                verdict, score = 'weak', 2
            if score > best_score:
                best, best_score = verdict, score
    return best


def norm_email(e):
    return (e or '').strip().lower()


def compare_sets(a, b, normalize=lambda x: (x or '').strip().lower()):
    a = {normalize(x) for x in a if normalize(x)}
    b = {normalize(x) for x in b if normalize(x)}
    if not a or not b:
        return 'missing'
    return 'same' if a & b else 'different'


def is_system(src, tgt, label):
    usernames = {(src.get('username') or '').lower(), (label or '').lower()}
    usernames |= {u.lower() for u in (tgt.get('username') or '').split(',')}
    if usernames & SYSTEM_USERNAMES:
        return True
    for rec in (src, tgt):
        for n in rec.get('names') or []:
            text = ' '.join(norm_tokens(n.get('given')) + norm_tokens(n.get('family')))
            if text in SYSTEM_NAME_WORDS:
                return True
    return False


def classify(src, tgt, label=''):
    """Returns (verdict, [reasons]) for one mapping."""
    if src['uuid'] and src['uuid'] == tgt['uuid']:
        return 'OK', ['same uuid']
    if src.get('person_uuid') and src['person_uuid'] == tgt.get('person_uuid'):
        return 'OK', ['same person uuid']
    if is_system(src, tgt, label):
        return 'SYSTEM', ['system or shared account: check by hand if it matters']

    names = compare_names(src['names'], tgt['names'])
    email = compare_sets(src['emails'], tgt['emails'], norm_email)
    gender = compare_sets([src.get('gender')], [tgt.get('gender')])
    pids = compare_sets(src['provider_ids'], tgt['provider_ids'])
    reasons = [f'names {names}', f'email {email}', f'gender {gender}', f'provider id {pids}']
    conflict = email == 'different' or gender == 'different'

    if names == 'different':
        verdict = 'CHECK' if email == 'same' else 'MISMATCH'
    elif names == 'family-changed':
        verdict = 'CHECK'
    elif names == 'same':
        verdict = 'CHECK' if conflict else 'OK'
    elif names == 'similar':
        verdict = 'OK' if email == 'same' else ('CHECK' if conflict else 'LIKELY')
    elif names == 'weak':
        verdict = 'LIKELY' if email == 'same' else 'CHECK'
    else:  # missing
        verdict = {'same': 'LIKELY', 'different': 'MISMATCH'}.get(email, 'UNKNOWN')
    return verdict, reasons


# ---------------------------------------------------------------- report

def fmt_names(names):
    return ' / '.join(' '.join(x for x in (n.get('given'), n.get('middle'), n.get('family'), n.get('family2')) if x)
                      for n in names)


COLUMNS = ['kind', 'verdict', 'reasons', 'source_uuid', 'source_label', 'source_username', 'target_uuid',
           'target_username', 'source_names', 'target_names', 'source_email', 'target_email', 'source_gender',
           'target_gender', 'source_provider_ids', 'target_provider_ids', 'target_retired', 'source_file']


def check(site, mapping_files, files, target_users, target_providers):
    rows = []
    for kind, mapping_file in mapping_files:
        if not mapping_file:
            continue
        targets = target_users if kind == 'user' else target_providers
        for s_uuid, label, t_uuid in load_mapping_file(mapping_file):
            row = {'kind': kind, 'source_uuid': s_uuid, 'source_label': label, 'target_uuid': t_uuid}
            path = files.get(f'{s_uuid}_{kind}.json')
            tgt_raw = targets.get(t_uuid)
            if kind == 'provider' and label == 'UnknownProvider':
                row.update(verdict='SYSTEM', reasons='UnknownProvider line added by step 08')
            elif not path:
                row.update(verdict='NO_SOURCE_FILE', reasons=f'no {s_uuid}_{kind}.json in the export directories')
            elif tgt_raw is None:
                row.update(verdict='NO_TARGET', reasons='target uuid not in the target dump', source_file=path)
            else:
                with open(path, encoding='utf-8') as f:
                    src = source_record(kind, json.load(f))
                tgt = target_record(kind, tgt_raw)
                verdict, reasons = classify(src, tgt, label)
                row.update(
                    verdict=verdict, reasons='; '.join(reasons), source_username=src['username'],
                    target_username=tgt['username'],
                    source_names=fmt_names(src['names']) or src.get('provider_name') or '',
                    target_names=fmt_names(tgt['names']) or tgt.get('provider_name') or '',
                    source_email=','.join(src['emails']), target_email=','.join(tgt['emails']),
                    source_gender=src.get('gender') or '', target_gender=tgt.get('gender') or '',
                    source_provider_ids=','.join(src['provider_ids']),
                    target_provider_ids=','.join(tgt['provider_ids']),
                    target_retired=tgt.get('retired'), source_file=path)
            rows.append(row)
    rows.sort(key=lambda r: (VERDICTS.index(r['verdict']), r['kind'], r.get('source_label') or ''))
    return rows


def write_csv(path, site, rows):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['site'] + COLUMNS, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow({'site': site, **r})


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('--site', required=True, help='site name for the report, e.g. cange')
    p.add_argument('--user-mappings', help='user_mappings.csv of the merge')
    p.add_argument('--provider-mappings', help='provider_mappings.csv of the merge')
    p.add_argument('--exports', required=True, nargs='+',
                   help='export directories to search (recursively) for <uuid>_user.json / _provider.json')
    p.add_argument('--target', required=True, help='output of target-users.sql (mysql -N -B)')
    p.add_argument('--out', required=True, help='review CSV to write (created with mode 600)')
    a = p.parse_args(argv)
    if not a.user_mappings and not a.provider_mappings:
        p.error('give --user-mappings and/or --provider-mappings')

    target_users, target_providers = load_target(a.target)
    files = index_export_files(a.exports)
    rows = check(a.site, [('user', a.user_mappings), ('provider', a.provider_mappings)], files,
                 target_users, target_providers)
    write_csv(a.out, a.site, rows)

    counts = Counter((r['kind'], r['verdict']) for r in rows)
    print(f'{a.site}: {len(rows)} mappings checked; target dump has {len(target_users)} users, '
          f'{len(target_providers)} providers; {len(files)} export files found')
    for kind in ('user', 'provider'):
        line = ', '.join(f'{v} {counts[(kind, v)]}' for v in VERDICTS if counts[(kind, v)])
        if line:
            print(f'  {kind}s: {line}')
    print(f'Review list: {a.out} (holds staff names and emails: keep it local)')
    return 0


if __name__ == '__main__':
    sys.exit(main())

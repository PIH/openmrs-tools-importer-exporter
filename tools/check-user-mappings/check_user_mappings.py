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
import importlib.util
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Most severe first: the order of the review CSV.
VERDICTS = ['MISMATCH', 'CHECK', 'UNKNOWN', 'NO_SOURCE_FILE', 'NO_TARGET', 'LIKELY', 'SYSTEM', 'OK']

# fix-user-mappings' export walk: site_export_records counts exactly the entries its moves would collect
FIX_EXPORTS = Path(__file__).resolve().parent.parent / 'fix-user-mappings' / 'exports.py'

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


# Allowed widths per row type (U and L also take their older, shorter form).
TARGET_ROW_WIDTH = {'U': (7, 9, 10), 'P': (8,), 'N': (6,), 'A': (5,), 'R': (3,), 'L': (3, 4), 'O': (4,), 'E': (5,)}

# The standard OpenMRS "Telephone Number" person attribute type; target types named like a phone are added to it.
TELEPHONE_ATTRIBUTE_TYPE = '14d4f066-15f5-102d-96e4-000c29c2a5d7'
PHONE_TYPE_NAME = re.compile(r'phone|t[ée]l[ée]phone', re.IGNORECASE)


def parse_ts(value):
    """A lastLoginTimestamp value (epoch milliseconds or seconds, or an ISO date) as a UTC datetime, or None."""
    if value in (None, ''):
        return None
    v = str(value).strip()
    try:
        n = float(v)
        return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=timezone.utc)
    except ValueError:
        pass
    try:
        d = datetime.fromisoformat(v.replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def latest(values):
    """The latest of some timestamp values (as given), or None."""
    dated = [(parse_ts(v), v) for v in values if parse_ts(v)]
    return max(dated)[1] if dated else None


def fmt_ts(value):
    d = parse_ts(value)
    return d.strftime('%Y-%m-%d %H:%M') if d else ''


def load_target(path):
    """Reads target-users.sql output (mysql -N -B). Returns ({user uuid: rec}, {provider uuid: rec}, meta) with the
    fields target_record expects; meta = {'roles': {provider role uuid: name}, 'phone_types': {attribute type uuid},
    'locations': {uuid: (name, parent uuid)}, 'encounters': {user uuid: [(location uuid, day, count)]}}."""
    users, providers, names, user_by_person = {}, {}, {}, {}
    attributes, roles, phone_types, last_login = {}, {}, {TELEPHONE_ATTRIBUTE_TYPE}, {}
    force_password, locations, encounters = {}, {}, {}
    with open(path, encoding='utf-8') as f:
        for n, line in enumerate(f, 1):
            line = line.rstrip('\n')
            if not line:
                continue
            cols = [_unbatch(v) for v in line.split('\t')]
            if cols[0] not in TARGET_ROW_WIDTH or len(cols) not in TARGET_ROW_WIDTH[cols[0]]:
                sys.exit(f'{path}:{n}: not a row of target-users.sql; run it with mysql -N -B (see README.md)')
            if cols[0] == 'U':
                _, uuid, username, email, retired, person_uuid, gender, *changed = cols
                users[uuid] = {'kind': 'user', 'uuid': uuid, 'username': username, 'email': email,
                               'retired': retired, 'person_uuid': person_uuid, 'gender': gender,
                               'date_changed': changed[0] if changed else None,
                               'changed_by': changed[1] if changed else None,
                               'date_created': changed[2] if len(changed) > 2 else None}
                if person_uuid:
                    user_by_person.setdefault(person_uuid, []).append(users[uuid])
            elif cols[0] == 'P':
                _, uuid, identifier, pname, retired, person_uuid, gender, role_uuid = cols
                providers[uuid] = {'kind': 'provider', 'uuid': uuid, 'identifier': identifier,
                                   'provider_name': pname, 'retired': retired, 'person_uuid': person_uuid,
                                   'gender': gender, 'role_uuid': role_uuid}
            elif cols[0] == 'A':
                _, person_uuid, type_uuid, type_name, value = cols
                attributes.setdefault(person_uuid, []).append((type_uuid, value))
                if type_name and PHONE_TYPE_NAME.search(type_name):
                    phone_types.add(type_uuid)
            elif cols[0] == 'R':
                roles[cols[1]] = cols[2]
            elif cols[0] == 'L':
                if len(cols) == 3:  # older dumps: lastLoginTimestamp only
                    last_login[cols[1]] = cols[2]
                elif cols[2] == 'lastLoginTimestamp':
                    last_login[cols[1]] = cols[3]
                elif cols[2] == 'forcePassword':
                    force_password[cols[1]] = cols[3]
            elif cols[0] == 'O':
                locations[cols[1]] = (cols[2], cols[3])
            elif cols[0] == 'E':
                _, creator, location, day, count = cols
                encounters.setdefault(creator, []).append((location, day, int(count)))
            else:
                _, person_uuid, given, middle, family, family2 = cols
                names.setdefault(person_uuid, []).append(
                    {'given': given, 'middle': middle, 'family': family, 'family2': family2})
    ids_by_person = {}
    for pr in providers.values():
        if pr['person_uuid'] and pr['identifier']:
            ids_by_person.setdefault(pr['person_uuid'], []).append(pr['identifier'])
    def phones(person_uuid):
        return [v for t, v in attributes.get(person_uuid, []) if t in phone_types and v] if person_uuid else []
    for u in users.values():
        u['names'] = names.get(u['person_uuid'], [])
        u['provider_ids'] = ids_by_person.get(u['person_uuid'], [])
        u['phones'] = phones(u['person_uuid'])
        u['last_login'] = last_login.get(u['uuid'])
        u['force_password'] = force_password.get(u['uuid'])
    for pr in providers.values():
        same_person = user_by_person.get(pr['person_uuid'], []) if pr['person_uuid'] else []
        pr['names'] = names.get(pr['person_uuid'], []) if pr['person_uuid'] else []
        pr['usernames'] = [u['username'] for u in same_person if u['username']]
        pr['emails'] = [u['email'] for u in same_person if u['email']]
        pr['phones'] = phones(pr['person_uuid'])
        pr['last_login'] = latest([u['last_login'] for u in same_person])
        pr['role'] = roles.get(pr['role_uuid'], pr['role_uuid']) if pr['role_uuid'] else None
    return users, providers, {'roles': roles, 'phone_types': phone_types, 'locations': locations,
                              'encounters': encounters}


def site_location_set(locations, wanted):
    """The locations given (uuid or exact name, case ignored) and all their descendants. Exits on an unknown one."""
    by_name = {}
    for uuid, (name, _parent) in locations.items():
        by_name.setdefault((name or '').strip().lower(), []).append(uuid)
    roots = set()
    for w in wanted:
        if w in locations:
            roots.add(w)
        elif by_name.get(w.strip().lower()):
            roots.update(by_name[w.strip().lower()])
        else:
            sys.exit(f'--site-location {w}: no location with this uuid or name in the target dump')
    children = {}
    for uuid, (_name, parent) in locations.items():
        if parent:
            children.setdefault(parent, []).append(uuid)
    found, todo = set(), list(roots)
    while todo:
        loc = todo.pop()
        if loc not in found:
            found.add(loc)
            todo.extend(children.get(loc, []))
    return found


def _names_from_rest_person(person):
    return [{'given': n.get('givenName'), 'middle': n.get('middleName'),
             'family': n.get('familyName'), 'family2': n.get('familyName2')}
            for n in (person or {}).get('names') or []]


def source_record(kind, data, meta=None):
    """The fields we compare, from a REST export (USER_CUSTOM_REP / PROVIDER_CUSTOM_REP). meta is load_target's: it
    says which attribute types are phone numbers and names the provider roles."""
    meta = meta or {}
    phone_types = meta.get('phone_types') or {TELEPHONE_ATTRIBUTE_TYPE}
    person = data.get('person') or {}
    rec = {'uuid': data.get('uuid'), 'person_uuid': person.get('uuid'), 'gender': person.get('gender'),
           'names': _names_from_rest_person(person),
           'phones': [a.get('value') for a in person.get('attributes') or []
                      if (a.get('attributeType') or {}).get('uuid') in phone_types and a.get('value')]}
    if kind == 'user':
        rec.update(username=data.get('username'), emails=[data.get('email')] if data.get('email') else [],
                   provider_ids=[], last_login=(data.get('userProperties') or {}).get('lastLoginTimestamp'))
    else:
        role_uuid = (data.get('providerRole') or {}).get('uuid')
        rec.update(username='', emails=[], provider_ids=[data['identifier']] if data.get('identifier') else [],
                   provider_name=data.get('name'),
                   role=(meta.get('roles') or {}).get(role_uuid, role_uuid) if role_uuid else None)
    return rec


def target_record(kind, rec):
    out = {'uuid': rec.get('uuid'), 'person_uuid': rec.get('person_uuid'), 'gender': rec.get('gender'),
           'names': rec.get('names') or [], 'retired': rec.get('retired'), 'phones': rec.get('phones') or [],
           'last_login': rec.get('last_login'), 'date_changed': rec.get('date_changed'),
           'changed_by': rec.get('changed_by'), 'force_password': rec.get('force_password')}
    if kind == 'user':
        out.update(username=rec.get('username') or '', emails=[rec['email']] if rec.get('email') else [],
                   provider_ids=rec.get('provider_ids') or [])
    else:
        out.update(username=','.join(u for u in rec.get('usernames') or [] if u), emails=rec.get('emails') or [],
                   provider_ids=[rec['identifier']] if rec.get('identifier') else [],
                   provider_name=rec.get('provider_name'), role=rec.get('role'))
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


def norm_phone(p):
    """Digits only, last 8 (a Haitian number with or without +509 / 509 / 00509). Too short to tell: ''."""
    digits = re.sub(r'\D', '', p or '')
    return digits[-8:] if len(digits) >= 7 else ''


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
    phone = compare_sets(src.get('phones') or [], tgt.get('phones') or [], norm_phone)
    pids = compare_sets(src['provider_ids'], tgt['provider_ids'])
    reasons = [f'names {names}', f'email {email}', f'phone {phone}', f'gender {gender}', f'provider id {pids}']
    if 'role' in src or 'role' in tgt:  # providers: reported, never changes the verdict (many share a role)
        reasons.append(f"provider role {compare_sets([src.get('role')], [tgt.get('role')])}")
    # Email or phone the same: strong sign of one person. Different: against it, but people change numbers and
    # addresses, so on its own it only turns a name match into CHECK.
    contact_same = email == 'same' or phone == 'same'
    conflict = email == 'different' or phone == 'different' or gender == 'different'

    if names == 'different':
        verdict = 'CHECK' if contact_same else 'MISMATCH'
    elif names == 'family-changed':
        verdict = 'CHECK'
    elif names == 'same':
        verdict = 'CHECK' if conflict else 'OK'
    elif names == 'similar':
        verdict = 'OK' if contact_same else ('CHECK' if conflict else 'LIKELY')
    elif names == 'weak':
        verdict = 'LIKELY' if contact_same else 'CHECK'
    else:  # missing
        verdict = 'LIKELY' if contact_same else ('MISMATCH' if email == 'different' else 'UNKNOWN')
    return verdict, reasons


# ---------------------------------------------------------------- report

def fmt_names(names):
    return ' / '.join(' '.join(x for x in (n.get('given'), n.get('middle'), n.get('family'), n.get('family2')) if x)
                      for n in names)


COLUMNS = ['kind', 'verdict', 'reasons', 'source_uuid', 'source_label', 'source_username', 'target_uuid',
           'target_username', 'source_names', 'target_names', 'source_email', 'target_email', 'source_gender',
           'target_gender', 'source_phone', 'target_phone', 'source_provider_ids', 'target_provider_ids',
           'source_provider_role', 'target_provider_role', 'source_last_login', 'target_last_login', 'target_retired',
           'target_retired_before_merge', 'target_login_after_merge', 'reactivated_and_logged_in',
           'target_changed_since_merge', 'target_force_password', 'target_site_encounters_before',
           'target_other_encounters_before', 'target_site_encounters_after', 'target_other_encounters_after',
           'new_account_since_merge', 'also_mapped_from', 'site_export_records', 'source_file']


def merge_columns(kind, tgt, merge_time, retired_before, site_locations=None, encounters=None, utc_offset=-5,
                  other_merge_times=()):
    """What happened to the target account around the merge. Users only; '' where the input to tell is missing.
    None of these say WHO did it: read them with the verdict (OK = the right person, MISMATCH = maybe not).

    - reactivated_and_logged_in: the account was retired before the merge (so HAI-1321 gave it the source user's
      password and step 20 un-retired it) and someone logged into it after the merge.
    - target_changed_since_merge: the user record changed after the merge, by another user ('by another user') or by
      the account itself ('by itself'); an admin password reset shows here (so do role or name edits). A change in
      the two days after this merge or another one (other_merge_times) is the merge's own ('by this merge', 'by a
      later merge'). Only the last change is stored, so a later merge hides an earlier admin change.
    - target_site_encounters_* / target_other_encounters_*: encounters the account created at the site's locations
      or elsewhere, before the merge day and from the second day after it (the import's own days are left out:
      imported records keep their own dates, but the import ran into the next day). Server dates are local
      (utc_offset hours)."""
    if kind != 'user':
        return {}
    before = '' if retired_before is None else ('yes' if tgt['uuid'] in retired_before else 'no')
    login = parse_ts(tgt.get('last_login'))
    after = '' if merge_time is None or login is None else ('yes' if login > merge_time else 'no')
    out = {'target_retired_before_merge': before, 'target_login_after_merge': after,
           'reactivated_and_logged_in': 'yes' if before == 'yes' and after == 'yes' else '',
           'target_force_password': tgt.get('force_password') or ''}
    changed = parse_ts(tgt.get('date_changed'))
    changed_utc = changed.replace(tzinfo=timezone.utc) - timedelta(hours=utc_offset) if changed else None
    if merge_time and changed_utc and changed_utc > merge_time:
        def during(t):
            return t - timedelta(hours=1) <= changed_utc <= t + timedelta(days=2)
        if during(merge_time):
            who = 'by this merge'
        elif any(during(t) for t in other_merge_times if t > merge_time):
            who = 'by a later merge (hides any earlier change)'
        elif tgt.get('changed_by') == tgt['uuid']:
            who = 'by itself'
        else:
            who = 'by another user'
        out['target_changed_since_merge'] = f'{who} {changed.strftime("%Y-%m-%d %H:%M")} (server time)'
    else:
        out['target_changed_since_merge'] = ''
    if merge_time and site_locations is not None and encounters is not None:
        merge_day = (merge_time + timedelta(hours=utc_offset)).date()
        counts = Counter()
        for location, day, n in encounters.get(tgt['uuid'], []):
            d = datetime.strptime(day, '%Y-%m-%d').date()
            period = 'before' if d < merge_day else ('after' if d > merge_day + timedelta(days=1) else None)
            if period:
                counts[('site' if location in site_locations else 'other', period)] += n
        for where in ('site', 'other'):
            for period in ('before', 'after'):
                out[f'target_{where}_encounters_{period}'] = counts[(where, period)]
    return out


def username_key(username):
    return re.sub(r'[^a-z0-9]', '', (username or '').lower())


def new_accounts_since_merge(src, target_users, merge_time, exclude_uuids=frozenset(), other_merge_times=(),
                             site_locations=None, encounters=None, utc_offset=-5):
    """Target accounts created after the merge that look like the source person's own new account: same or similar
    names, same email or phone, or a username that contains the source username (rjeanty2, r.jeanty, rjeanty-hsn).
    A username alone doesn't count when the names are different. Accounts the merges imported (exclude_uuids: the
    uuids in the export) are left out; one created around another merge's time is marked, since that merge may have
    imported the same person from another site. Returns one '|'-separated string, oldest first; '' when none.
    It finds accounts that match; it can't say why they were made."""
    if merge_time is None:
        return ''
    skey = username_key(src.get('username'))
    found = []
    for u in target_users.values():
        if u['uuid'] in exclude_uuids or u['uuid'] == src.get('uuid'):
            continue
        created = parse_ts(u.get('date_created'))
        if created is None:
            continue
        created_utc = created.replace(tzinfo=timezone.utc) - timedelta(hours=utc_offset)
        if created_utc <= merge_time:
            continue
        cand = target_record('user', u)
        names = compare_names(src['names'], cand['names'])
        why = [f'names {names}'] if names in ('same', 'similar') else []
        if compare_sets(src['emails'], cand['emails'], norm_email) == 'same':
            why.append('email same')
        if compare_sets(src.get('phones') or [], cand['phones'], norm_phone) == 'same':
            why.append('phone same')
        if len(skey) >= 5 and skey in username_key(u['username']) and names != 'different':
            why.append('username variant')
        if not why:
            continue
        if any(t - timedelta(hours=1) <= created_utc <= t + timedelta(days=2) for t in other_merge_times):
            why.append('created during another merge: maybe imported from another site')
        if str(u.get('retired')) in ('1', 'true', 'True'):
            why.append('retired')
        use = f"last login {fmt_ts(u.get('last_login')) or 'none'}"
        if encounters is not None:
            day0 = created.date()
            enc = [(loc, n) for loc, day, n in encounters.get(u['uuid'], [])
                   if datetime.strptime(day, '%Y-%m-%d').date() >= day0]
            use += f', encounters {sum(n for _, n in enc)}'
            if site_locations is not None:
                use += f' ({sum(n for loc, n in enc if loc in site_locations)} at the site)'
        found.append((created, f"{u['username']} (created {created.strftime('%Y-%m-%d')} server time; "
                               f"{', '.join(why)}; {use})"))
    return ' | '.join(text for _, text in sorted(found))


def load_other_mappings(specs, kind):
    """--other-user-mappings / --other-provider-mappings SITE=PATH: {target uuid: ['SITE: label', ...]} from the
    other merges' mapping files, to flag target accounts that more than one site was mapped onto."""
    out = {}
    for spec in specs:
        site, sep, path = spec.partition('=')
        if not sep or not site or not path:
            sys.exit(f'--other-{kind}-mappings {spec}: give SITE=PATH')
        for _s_uuid, label, t_uuid in load_mapping_file(path):
            if label != 'UnknownProvider':
                out.setdefault(t_uuid, []).append(f'{site}: {label}')
    return out


def load_retired_log(path):
    """Target uuids from step 08/14's mapped-users-retired-on-target-<site>.csv (column target_uuid)."""
    with open(path, encoding='utf-8') as f:
        return {r['target_uuid'] for r in csv.DictReader(f) if r.get('target_uuid')}


def fix_exports():
    """The fix tool's exports module (tools/fix-user-mappings/exports.py), loaded from its file. Exits with a message
    when the file is not there."""
    if not FIX_EXPORTS.is_file():
        sys.exit(f'{FIX_EXPORTS} not found: site_export_records needs the fix-user-mappings folder next to this one '
                 '(tools/fix-user-mappings)')
    spec = importlib.util.spec_from_file_location('fix_user_mappings_exports', FIX_EXPORTS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def export_person(path):
    """person.uuid of a <uuid>_user.json / _provider.json export, or None."""
    if not path:
        return None
    try:
        with open(path, encoding='utf-8') as f:
            person = json.load(f).get('person')
    except (OSError, ValueError, AttributeError):
        return None
    uuid = person.get('uuid') if isinstance(person, dict) else None
    return uuid.lower() if isinstance(uuid, str) and uuid else None


def export_record_counts(export_dirs, user_people, provider_people, tz):
    """{site user uuid: its export records} for user_people ({site user uuid: its person uuid or None}): the export
    entries fix-user-mappings would collect for the user and for every site provider of the same person
    (provider_people: {site provider uuid: person uuid}). One walk of the exports with the fix tool's own code
    (exports.collect_entries, then exports.pick_entries per user), so the two tools count the same. tz: the server
    time zone (the entries' dates; they do not change the count)."""
    ex = fix_exports()
    providers_of = {}
    for prov, person in provider_people.items():
        if person:
            providers_of.setdefault(person, set()).add(prov)
    entries = ex.collect_entries([Path(d) for d in export_dirs], set(user_people), set(provider_people), tz)
    by_value = {}
    for e in entries:
        by_value.setdefault(e.site_value, []).append(e)
    out = {}
    for user, person in user_people.items():
        provs = providers_of.get(person, set()) if person else set()
        candidates = [e for value in {user} | provs for e in by_value.get(value, [])]
        out[user] = len(ex.pick_entries(candidates, {user}, provs))
    return out


def check(site, mapping_files, files, target_users, target_providers, meta=None, merge_time=None,
          retired_before=None, site_locations=None, utc_offset=-5, other_merge_times=(), other_mappings=None,
          export_dirs=None, tz=None):
    """The review rows. With export_dirs (and tz), user rows get site_export_records (export_record_counts; the
    providers are those of the provider mapping file, by their export's person). The uuids of that count are
    lowercased, as fix-user-mappings reads its CSVs and mapping files."""
    rows = []
    records = None
    if export_dirs is not None:
        user_people, provider_people = {}, {}
        for kind, mapping_file in mapping_files:
            if not mapping_file:
                continue
            for s_uuid, label, _t in load_mapping_file(mapping_file):
                person = export_person(files.get(f'{s_uuid}_{kind}.json'))
                if kind == 'user':
                    user_people[s_uuid.lower()] = person
                elif label != 'UnknownProvider' and person:
                    provider_people[s_uuid.lower()] = person
        records = export_record_counts(export_dirs, user_people, provider_people, tz)
    # accounts the merges themselves imported keep their source uuids: never a "new account"
    exported_users = {name[:-len('_user.json')] for name in files if name.endswith('_user.json')}
    src_login_by_person = {}  # source person uuid -> last login of the source user, for the provider rows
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
                    src = source_record(kind, json.load(f), meta)
                tgt = target_record(kind, tgt_raw)
                if kind == 'user' and src.get('person_uuid'):
                    src_login_by_person[src['person_uuid']] = src.get('last_login')
                elif kind == 'provider':
                    src['last_login'] = src_login_by_person.get(src.get('person_uuid'))
                verdict, reasons = classify(src, tgt, label)
                row.update(
                    verdict=verdict, reasons='; '.join(reasons), source_username=src['username'],
                    target_username=tgt['username'],
                    source_names=fmt_names(src['names']) or src.get('provider_name') or '',
                    target_names=fmt_names(tgt['names']) or tgt.get('provider_name') or '',
                    source_email=','.join(src['emails']), target_email=','.join(tgt['emails']),
                    source_gender=src.get('gender') or '', target_gender=tgt.get('gender') or '',
                    source_phone=','.join(src['phones']), target_phone=','.join(tgt['phones']),
                    source_provider_role=src.get('role') or '', target_provider_role=tgt.get('role') or '',
                    source_provider_ids=','.join(src['provider_ids']),
                    target_provider_ids=','.join(tgt['provider_ids']),
                    source_last_login=fmt_ts(src.get('last_login')), target_last_login=fmt_ts(tgt.get('last_login')),
                    target_retired=tgt.get('retired'), source_file=path,
                    **merge_columns(kind, tgt, merge_time, retired_before, site_locations,
                                    (meta or {}).get('encounters') if site_locations is not None else None,
                                    utc_offset, other_merge_times))
                if kind == 'user' and verdict != 'SYSTEM':
                    row['new_account_since_merge'] = new_accounts_since_merge(
                        src, target_users, merge_time, exported_users | {t_uuid}, other_merge_times,
                        site_locations, (meta or {}).get('encounters') or None, utc_offset)
            if kind == 'user' and records is not None:
                row['site_export_records'] = records.get(s_uuid.lower(), 0)
            also = (other_mappings or {}).get(kind, {}).get(t_uuid)
            if also and row['verdict'] != 'SYSTEM':
                row['also_mapped_from'] = '; '.join(also)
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
    p.add_argument('--merge-time', help='when the merge imported the users, ISO in UTC (e.g. 2026-12-10T02:18Z): '
                                        'a later target login counts as after the merge')
    p.add_argument('--retired-log', help="the merge's mapped-users-retired-on-target-<site>.csv: target accounts "
                                         "that were retired before the merge")
    p.add_argument('--site-location', action='append', default=[],
                   help="the site's location on the target, uuid or exact name (its child locations count too); "
                        "repeat for several. With --merge-time: counts the account's encounters there vs elsewhere")
    p.add_argument('--server-utc-offset', type=float, default=-5,
                   help='hours from UTC of the target server clock, for its dates (default -5, Haiti)')
    p.add_argument('--server-timezone', default='America/New_York',
                   help="the target server's time zone, as fix-user-mappings' server_timezone (default "
                        "America/New_York), for the export walk of site_export_records")
    p.add_argument('--other-merge-time', action='append', default=[],
                   help="another merge's --merge-time (repeat): a new account created around then is marked, as "
                        "that merge may have imported the same person from another site")
    p.add_argument('--other-user-mappings', action='append', default=[], metavar='SITE=PATH',
                   help="another merge's user_mappings.csv (repeat): flags target accounts that site was mapped "
                        "onto too, in also_mapped_from")
    p.add_argument('--other-provider-mappings', action='append', default=[], metavar='SITE=PATH',
                   help="the same for another merge's provider_mappings.csv")
    a = p.parse_args(argv)
    if not a.user_mappings and not a.provider_mappings:
        p.error('give --user-mappings and/or --provider-mappings')
    try:
        tz = ZoneInfo(a.server_timezone)
    except Exception:  # unknown zone, bad key, or no tz database
        p.error(f'--server-timezone {a.server_timezone}: unknown time zone')

    merge_time = parse_ts(a.merge_time) if a.merge_time else None
    if a.merge_time and merge_time is None:
        p.error(f'--merge-time {a.merge_time}: not an ISO date-time')
    other_merge_times = [parse_ts(t) for t in a.other_merge_time]
    if None in other_merge_times:
        p.error('--other-merge-time: not an ISO date-time')
    retired_before = load_retired_log(a.retired_log) if a.retired_log else None
    target_users, target_providers, meta = load_target(a.target)
    site_locations = site_location_set(meta['locations'], a.site_location) if a.site_location else None
    if site_locations is not None and not meta['encounters']:
        sys.exit(f'{a.target}: no encounter rows (E): make the dump with the current target-users.sql')
    files = index_export_files(a.exports)
    rows = check(a.site, [('user', a.user_mappings), ('provider', a.provider_mappings)], files,
                 target_users, target_providers, meta, merge_time, retired_before, site_locations,
                 a.server_utc_offset, other_merge_times,
                 {'user': load_other_mappings(a.other_user_mappings, 'user'),
                  'provider': load_other_mappings(a.other_provider_mappings, 'provider')},
                 a.exports, tz)
    write_csv(a.out, a.site, rows)

    counts = Counter((r['kind'], r['verdict']) for r in rows)
    print(f'{a.site}: {len(rows)} mappings checked; target dump has {len(target_users)} users, '
          f'{len(target_providers)} providers; {len(files)} export files found')
    for kind in ('user', 'provider'):
        line = ', '.join(f'{v} {counts[(kind, v)]}' for v in VERDICTS if counts[(kind, v)])
        if line:
            print(f'  {kind}s: {line}')
    def by_verdict(label, test):
        n = Counter(r['verdict'] for r in rows if r['kind'] == 'user' and test(r))
        print(f'  {label}, users by verdict: ' + (', '.join(f'{v} {n[v]}' for v in VERDICTS if n[v]) or 'none'))
    if merge_time and retired_before is not None:
        by_verdict('reactivated and logged in since the merge', lambda r: r.get('reactivated_and_logged_in') == 'yes')
    if merge_time:
        by_verdict('user record changed by another user since the merge',
                   lambda r: (r.get('target_changed_since_merge') or '').startswith('by another user'))
    if merge_time:
        if not any(u.get('date_created') for u in target_users.values()):
            print('  new accounts since the merge: not checked (dump has no date_created; use the current '
                  'target-users.sql)')
        else:
            by_verdict('a matching account created since the merge', lambda r: r.get('new_account_since_merge'))
    if a.other_user_mappings or a.other_provider_mappings:
        for kind in ('user', 'provider'):
            n = Counter(r['verdict'] for r in rows if r['kind'] == kind and r.get('also_mapped_from'))
            print(f'  {kind}s also mapped from another site, by verdict: '
                  + (', '.join(f'{v} {n[v]}' for v in VERDICTS if n[v]) or 'none'))
    by_verdict('no export records (nothing to move; no fix needed unless reactivated)',
               lambda r: r.get('site_export_records') == 0)
    if site_locations is not None:
        print(f'  site locations: {len(site_locations)}')
        by_verdict('encounters at the site since the merge', lambda r: (r.get('target_site_encounters_after') or 0) > 0)
    print(f'Review list: {a.out} (holds staff names and emails: keep it local)')
    return 0


if __name__ == '__main__':
    sys.exit(main())

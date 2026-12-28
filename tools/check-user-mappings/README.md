# check-user-mappings

Finds source users and providers that a site merge mapped onto the wrong existing ZL Central account.
[HAI-1348](https://pihemr.atlassian.net/browse/HAI-1348).

Before HAI-1347, step 08 mapped a source user to an existing target user when the usernames were the same, even if
they were two different people. In the Cange merge one person was mapped onto another person's ZL Central account
with the same username, so their Cange records now point at the wrong account ([HAI-1346](https://pihemr.atlassian.net/browse/HAI-1346)).
This script compares each mapped source user or provider with the ZL Central account it was mapped onto and lists
the ones that look like different people.

**The review CSV and the target dump hold staff names and emails.** Keep them on your own machine (not in this repo,
Jira, Confluence, shared drives or AI tools) and delete them when done. The script prints only counts.

## Inputs

For each merge:

- the mapping files the import used: `user_mappings.csv` and `provider_mappings.csv` (step 08's output, with
  the `*.manual.csv` lines already merged in; format `<source-uuid> <label>,<target-uuid>`)
- the export directory from the migration archive. The script searches it for `<uuid>_user.json` and
  `<uuid>_provider.json`. The copy in `mapped_to_existing/` wins if there are others: mapped users were never created
  on ZL Central, so that file is the only record of the source side
- a dump of the ZL Central users, providers and names, from [`target-users.sql`](target-users.sql). Take it from
  ZL Central as it is now (prod, or a recent copy of it), since some mappings point at accounts that an earlier
  merge created. One dump works for all three merges.

## Running it

Make the target dump (read-only; plain SQL that works on MySQL 5.6 and later):

```
mysql -N -B --default-character-set=utf8 -u <user> -p <db> < target-users.sql > target-users.tsv
```

`-N -B` matters: the script reads tab-separated rows. Don't add `-r`.

Then, for each merge:

```
./check_user_mappings.py --site cange \
  --user-mappings <archive>/mappings/user_mappings.csv \
  --provider-mappings <archive>/mappings/provider_mappings.csv \
  --exports <archive>/exports \
  --target target-users.tsv \
  --out cange-user-mapping-review.csv
```

Python 3.8 or later, standard library only. `--exports` takes several directories if the files are split up.

Optional, for the HSN and SSPE merges (which gave mapped accounts that were retired on the target the source
password, HAI-1321): `--merge-time` (when the users were imported, ISO in UTC, e.g. `2026-12-10T02:18Z`) and
`--retired-log` (the merge's `mapped-users-retired-on-target-<site>.csv`). The CSV then says, for each user, whether
the target account was retired before the merge and was logged into after it (`case_a` = `yes`): most likely the
source person has been using that account since the merge.

## What it compares

1. **Same user uuid or same person uuid** on both sides: the same person, OK. (ZL sites share part of their
   history, and users created by an earlier merge keep their source uuids.)
2. **Names**: every non-voided source name against every non-voided target name, given names (with middle names)
   and family names separately. Accents, case, punctuation and HTML entities are ignored, and given and family
   swapped is allowed. Each part is *same*, *partial* (all of one side's words are in the other: `Marie Carmele` /
   `Carmele`), *close* (a likely typo), *initial* (`R.` or `Ray` / `Raymond`) or *different*. Sharing one word isn't
   enough: `Jean Robert` / `Jean Claude` is different. A family name match with a different given name, which is
   the HAI-1346 case, is a mismatch. The other way round (given names agree, family names differ) is only CHECK:
   it may be one person whose family name changed, for example at marriage, and the shared username fits that.
3. **Email** (case-insensitive), **phone number**, **gender** and **provider identifier**, where both sides have one.
   Phone numbers come from the person attributes of the standard Telephone Number type, plus any target attribute
   type whose name has "phone" or "téléphone" in it; only the last 8 digits are compared, so `+509 3712-3456` and
   `37123456` agree. The same email or phone counts strongly for one person. A different one counts against it, but
   people change numbers, so on its own it only turns a name match into CHECK. Provider identifiers are often
   generated per server, so they are reported but don't change the verdict.
4. **Provider role** (providers only): shown in the CSV and in `reasons`, but it never changes the verdict, since
   many providers share a role.
5. **Last login** (`lastLoginTimestamp` user property) of both accounts: shown in the CSV only, never in the verdict.
   One person can use two servers, and the target's value has been overwritten by logins since the merge.

## Verdicts

The CSV is sorted most severe first.

| Verdict | Meaning |
|---|---|
| `MISMATCH` | Names differ (and the email doesn't agree), or no names and the emails differ. Very likely different people. |
| `CHECK` | Mixed signals: same given names but a different family name (name change?), same names but a different email, phone or gender, an initial only, or different names but the same email or phone. |
| `UNKNOWN` | Not enough data on one side to say. |
| `NO_SOURCE_FILE` | No `<uuid>_user.json` / `_provider.json` found under `--exports`. |
| `NO_TARGET` | The target uuid is not in the dump (account deleted or wrong dump). |
| `LIKELY` | Similar names (partial, typo, initial with the same email). Probably the same person. |
| `SYSTEM` | Shared or system account (admin, daemon, Unknown Provider ...) or the UnknownProvider line. |
| `OK` | Same uuid, or same names with nothing contradicting them. |

The `reasons` column gives the result of each comparison (`names different; email missing; gender different; ...`).
Each confirmed mismatch needs its own cleanup ticket, like HAI-1346.

## Lost mapping files (Cange)

The Cange merge's mapping files are lost. [`rebuild_mappings.py`](rebuild_mappings.py) rebuilds them from the
export: that merge mapped by username only, and the importer moved every mapped user and provider export to
`mapped_to_existing/`. So each `<uuid>_user.json` there maps to the target user with the same username (compared
the way MySQL does: case-insensitive, trailing spaces ignored), and each `<uuid>_provider.json` to the provider of
that target user's person. What it can't rebuild is listed in `rebuild-problems.csv`. It assumes no target
username was changed since the merge (such a user shows up as "no target user with this username").

```
./rebuild_mappings.py --mapped-dir <archive>/exports/mapped_to_existing --target target-users.tsv --out-dir cange-mappings
./check_user_mappings.py --site cange --user-mappings cange-mappings/user_mappings.csv \
  --provider-mappings cange-mappings/provider_mappings.csv --exports <archive>/exports \
  --target target-users.tsv --out cange-user-mapping-review.csv
```

## Tests

```
python3 -m unittest test_check_user_mappings
```

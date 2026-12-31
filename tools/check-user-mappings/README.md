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

To fix the rows the review marks, see [`../fix-user-mappings`](../fix-user-mappings/README.md).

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

Python 3.9 or later, standard library only. `--exports` takes several directories if the files are split up.

**Export records.** Every user row gets `site_export_records`: how many records of the site's export carry the
site user (`creator`, `changed_by`) or any site provider of the same person (encounter provider, orderer,
dispenser, ...). The providers are those in `--provider-mappings` whose `<uuid>_provider.json` names the user's
person; without `--provider-mappings` the user alone is counted. It is counted with fix-user-mappings' own code
(`../fix-user-mappings/exports.py`, which must be next to this folder), so it is the same number that tool's moves
would collect and that its `retire` refusal checks. `0` means nothing imported carries this site user: the row
needs no fix, unless the merge reactivated the account (`target_retired_before_merge` = `yes`), which
fix-user-mappings' case `retire` undoes. The screen counts the users with `0` by verdict. This walks every export
file (patients too), so it takes longer than the rest. `--server-timezone` (default `America/New_York`, as
fix-user-mappings' `server_timezone`) is the zone the walk converts the export's dates to; it does not change the
count.

Optional, about what happened to each target user account since the merge (users only; CSV columns, never the
verdict):

- `--merge-time`: when the users were imported, ISO in UTC (e.g. `2026-12-10T02:18Z`). Gives
  `target_login_after_merge`, `target_changed_since_merge` and `target_force_password`.
  - `target_changed_since_merge`: the account's `date_changed` is after the merge, `by another user` (an admin, who
    may have reset the password or edited the account) or `by itself` (the user changed their own password or
    settings). A change in the two days after this merge is `by this merge`, and one around a later merge
    (`--other-merge-time`) is `by a later merge`: only the last change is stored, so a later merge hides an earlier
    admin change. The dump's `date_changed` is server-local time; `--server-utc-offset` (default `-5`, ZL Central) turns
    it into UTC.
- `--retired-log`: the merge's `mapped-users-retired-on-target-<site>.csv`. The HSN and SSPE merges gave mapped
  accounts that were retired on the target the source user's password (HAI-1321), and un-retired them. Gives
  `target_retired_before_merge` and `reactivated_and_logged_in`.
  - `reactivated_and_logged_in` = `yes`: the account was retired before the merge, got the source password, and
    has been logged into since. **It doesn't say who logged in.** Read it with the verdict: for an `OK` row it is the
    right person; for a `MISMATCH` row it is most likely the source person, now working as the wrong account.
- `--site-location` (repeatable; a location uuid or exact name, its child locations included): the site's
  locations on the target, for example the site's facility uuid (`SOURCE_FACILITY_UUID` in `migration.env`). Gives
  encounter counts the target account created at the site's locations and elsewhere, before and after the merge:
  `target_site_encounters_before`, `target_other_encounters_before`, `target_site_encounters_after`,
  `target_other_encounters_after`. The merge day and the next day are left out, so the import itself is not counted.
  An account with no site work before the merge and a lot after it is being used by someone at the site.
  Needs the `O` and `E` rows of the dump; the encounter query is heavy, so run it on a copy.
- With `--merge-time`, `new_account_since_merge` lists target accounts created after the merge that look like the
  source person's own new account: same or similar names, the same email or phone, or a username that contains the
  source username (`rjeanty2`, `r.jeanty`, `rjeanty-hsn`; not when the names are different). Each comes with its
  creation date, why it matched, its last login and its encounters since then (at the site, with
  `--site-location`). Accounts the merges imported are left out (they keep their source uuids, which are in the
  export). `--other-merge-time` (repeatable) gives the other merges' times: an account created around then is
  marked, since that merge may have imported the same person from another site. An account created with a very
  different spelling and no email or phone isn't found, and a match doesn't say why the account was made.
- `--other-user-mappings SITE=PATH` and `--other-provider-mappings SITE=PATH` (repeatable): the other merges'
  mapping files. `also_mapped_from` then lists the other sites (and their usernames) mapped onto the same target
  account. Where more than one of them is wrong, decide whether those site users are one person or several before
  fixing the account.

## What it compares

1. **Same user uuid or same person uuid** on both sides: the same person, OK. (ZL sites share part of their
   history, and users created by an earlier merge keep their source uuids.)
2. **Names**: every non-voided source name against every non-voided target name, given names (with middle names)
   and family names separately. Accents, case, punctuation and HTML entities are ignored, and given and family
   swapped is allowed. Each part is *same*, *partial* (all of one side's words are in the other: `Marie Carmele` /
   `Carmele`), *close* (a likely typo), *initial* (`R.` or `Ray` / `Raynaldfake`) or *different*. Sharing one word isn't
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
6. **Since the merge** (optional, see above): reactivation and login, account changes, forced password change,
   encounters at the site's locations and matching accounts created since. Shown in the CSV only, never in the verdict.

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

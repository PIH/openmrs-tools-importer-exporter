# Fix wrongly mapped users (HAI-1349): design

Status: draft for review, 2026-12-28. Ticket: HAI-1349 (epic HAI-1080). Finder: HAI-1348,
[`tools/check-user-mappings`](../../../tools/check-user-mappings/README.md).

## Intent

The Cange, HSN and SSPE merges mapped site users and providers onto existing ZL Central accounts by username
only. Some of those were different people, so the site person's records now belong to the wrong ZL Central account.
HAI-1348 found them. After the team review, three CSVs list the accounts to fix and what to do with each. This tool
makes those fixes on ZL Central, and proves afterwards that they were made and nothing was left pointing at the
wrong account.

It runs on a local copy of ZL Central first, then on production during downtime. The person running it reads the
plan before applying it. On production they run it themselves (ssh); no AI is involved there.

## Goals

- Apply every reviewed decision in the three CSVs (format: HAI-1349 comment 200464): case 1, case 2 (by a login
  swap, below), skip `manual`, reuse an existing account, one account for a person found in two sites.
- Move site records exactly as the export files say: a column moves only where the export shows the site user (or
  site provider) in it. Never by name, and by date only for what happened after the merge in case 2.
- Dry run by default: a plan (counts per account and table) and the exact SQL, with no change made.
- Safe to run again after a failure part of the way through: each account is one transaction, and a rerun finds
  what is already done.
- A read-only verify mode that checks the end state of every account in the CSVs.
- One site at a time: `--site cange` dry-runs, applies or verifies only that site's rows, so one site can be fixed and
  checked before the next.
- Tests against the MySQL 5.6 test container, with made-up people only (the repo is public).

## Non-goals

- `manual` rows: listed and skipped, fixed by hand.
- Restarting OpenMRS, the search index and the PETL refresh: steps in the README, not done by the tool.
- Telling people their new usernames and passwords: the tool writes the list, people do the telling.
- The importer change that stops this happening again: HAI-1347.

## Anti-goals (failure even if it "works")

- A record that is not the site's moving to the new account: a location or concept whose uuid happens to be in an
  export, or the ZL Central person's own work.
- A password, hash or staff name printed to the screen or a log, or written anywhere but local files with mode 600.
- A partly fixed account: records moved but no login swap, or a new account with no provider.
- Running against the wrong database without noticing.

## Constraints

- Python 3.9+ (for `zoneinfo`), standard library only, like the other tools. It talks to MySQL only through a `mysql` command given
  on the command line (for example `docker exec -i mysql56 mysql -u root -p… openmrs`, or the same behind `ssh` on
  production), the way `migration/` does. MySQL 5.6: no JSON functions, no window functions, no CTEs.
- Changing `creator`, `changed_by` and the like is not possible through the REST API, so this is SQL.
- The site servers are shut down: no password hashes from them. The exports (`<site>/exports`, the
  `mapped_to_existing/<uuid>_user.json` / `_provider.json` and the patient files) and the dump format of
  `check-user-mappings/target-users.sql` are what there is.
- Export files hold patient data. The tool reads them only to collect uuids, and never prints their content.

## Approaches

How it runs (decided: 2).

1. Generate a SQL script and have the person run it. Every statement can be read, but the script carries hundreds
   of thousands of uuids, verify becomes a second script whose output is read back, and nothing stops a double run
   or a run against the wrong database.
2. **Chosen.** The tool talks to MySQL itself through a given `mysql` command, with a dry run (plan + SQL), `--apply`
   (one transaction per account, checks first, safe to rerun) and `--verify` (read-only). Same model as
   `fix-encounters-outside-visit`.
3. Bash scripts like `migration/`. Consistent, but the per-row decisions and uuid matching are hard to write and
   test in bash.

Case 2 (decided: the swap). The plan's first version moved the ZL Central person's whole history to a new
`{username}-central` account. Instead, case 2 does case 1's work and then swaps the logins: the ZL Central person's
history never moves, only far fewer site and since-merge rows do, and case 1 and case 2 share their code.

New accounts' passwords (decided): random, with a forced change at first login.

## What the tool does

### Input

- The three reviewed CSVs (header as written by `name-table.py`: decision columns `case`, `new_username`,
  `reuse_account_uuid`, `same_person_as`; id columns `central_user_uuid`, `central_provider_uuid`,
  `site_user_uuid`, `site_person_uuid`, `site_provider_uuid`). Other columns are ignored.
- Per site: the export directories and the merge time (UTC): Cange 2026-10-22T21:47Z, HSN 2026-12-10T02:18Z,
  SSPE 2026-12-21T23:54Z. Given in a small settings file, one section per site (CSV path, export dirs, merge time),
  since `same_person_as` needs all three sites in one run.
- `--mysql '<command>'`, `server_timezone` in the settings (default `America/Port-au-Prince`; database dates are server-local wall-clock, and Haiti observes daylight saving time, so never a fixed offset).

### Checks before any change (the whole run stops on any failure, nothing changed)

- Every remaining row has `case` = `1`, `2` or `manual`; ids are uuids; the CSV header is the expected one.
- Every `central_user_uuid` / `central_provider_uuid` exists on the target and belongs to the same person; the site
  user's export file exists and its person uuid is `site_person_uuid`.
- `new_username` is free on the target (or already belongs to this row's account, from an earlier run).
- `reuse_account_uuid` exists, case 1 only.
- Case 2 only where the account has been logged into since the merge.
- One ZL Central account in several files: the same `case` everywhere; `same_person_as` names a site whose file has
  a row for the same ZL Central account.
- The database is ZL Central: a global property or row-count sanity check, plus the db name printed and confirmed
  before `--apply` (builder's choice how).

### The site's records

Collected from that site's export files: every uuid of a record in a patient-data table (person, names,
identifiers, attributes, patient, visits, encounters, encounter providers, obs, orders, medication dispenses,
program enrollments and states, allergies, relationships, conditions, and whatever else the importer imports).
Records whose export has no uuid (for example addresses: the address representation has none) are matched through
their parent (the person). (My call:) the users and providers the merge imported (the site's `<uuid>_user.json` and
`_provider.json` outside `mapped_to_existing/`), their persons, names and attributes count as site records too: the
mapping was applied to their `creator`/`changed_by` as well. Only rows in this list of patient-data tables are ever touched by the "site records"
move: a metadata uuid in an export (location, concept, encounter type) is never matched. These uuids go into a
temporary table in the session.

### What the export says about each record

The importer copied each record's audit values from the export: `dateCreated` and `dateChanged` as they were on the
site, and `creator` and `changedBy` translated through the user mapping (so the site user became `X`). The export
files still hold the site's values. For every site record they give:

- `creator` and `dateCreated`, and (for most record types) `changedBy` and `dateChanged`, with site user uuids;
- the provider on encounter providers (`encounterProviders: provider, encounterRole`), orders (`orderer`) and
  medication dispenses (`dispenser`), with site provider uuids.

Not in the export: `voidedBy`/`retiredBy` (only unvoided records were exported, so a `voided_by` or `retired_by` on a
site record was set on ZL Central after the merge) and `changedBy` on users (left out of the user representation).

Encounter providers have no uuid in the export: they are matched through their encounter's uuid plus the provider
and encounter role.

So the tool builds, from the export, a list of exactly which column of which record held the site user or the site
provider: (table, record uuid or parent key, column, export date). That list, not dates, decides what moves.

### Case 1: the site person did not use the ZL Central account

Per row (`X` = the ZL Central account, `P` = its provider):

1. The site person's account: `reuse_account_uuid` if set; otherwise create it with the site uuids (user, person,
   provider), named `new_username` (`{username}-{site}`): person with gender, names and phone attributes from the
   export; user with the site roles that exist on the target; provider with the site provider role. Random
   password, stored as OpenMRS hashes it (salted SHA-512, builder to confirm against openmrs-core), and user
   property `forcePassword` = `true`.
2. On the site's records, exactly as the export says: a `creator` or `changed_by` moves from `X` to the new account
   only where the export shows the site user in it and the record's date (`date_created` / `date_changed`) still
   equals the export's (within the importer's audit-date tolerance). A provider column (encounter provider, orderer,
   dispenser) moves from `P` to the new provider only where the export shows the site provider. Anything else that
   now says `X` or `P` on a site record was done on ZL Central after the merge, by the ZL Central person, and stays:
   for example a `changed_by` with a later `date_changed`, any `voided_by`, an encounter provider added later.
3. If the merge reactivated `X` (retired on the target before the merge: the HSN/SSPE
   `mapped-users-retired-on-target-<site>.csv`), retire it again and wipe what HAI-1321/HAI-1334/HAI-1335 copied onto
   it: password and salt, secret question and answer, `authentication.secondaryType` and
   `authentication.totp.secret`. (My call:) the site facility the importer added to `X`'s allowed visit locations
   stays, since whether `X` had it before the merge can't be told; the new account gets the site facility.

### Case 2: the site person used the ZL Central account (login swap)

Assumption (agreed on HAI-1349): after the merge `X` was used by the site person or by the ZL Central person, not
both, since they are unlikely to share a password. Case 2 is chosen only where the site person entered data; an
account with work since the merge both at the site and at the ZL Central person's usual locations is `manual`. So
everything `X` and `P` did after the merge is the site person's, and `X`'s current password is one the site person
knows: either the site password copied by HAI-1321 or one an admin reset for them.

1. As case 1 step 1, under a temporary username, with `X`'s current roles as well as the site's, and `X`'s login
   state: the user properties for the second factor, secret question and authenticator app
   (`authentication.secondaryType`, `authentication.totp.secret`), the secret question and answer columns (hashed
   with the salt, so they move together with it), and `X`'s allowed visit locations. These are what the site person
   has been logging in with.
2. As case 1 step 2 (the export decides what moves on the site's records). Then, by date, since everything the
   account did after the merge is the site person's: every user column (from the database's foreign keys to
   `users`) equal to `X` whose matching date (`creator`/`date_created`, `changed_by`/`date_changed`,
   `voided_by`/`date_voided`, `retired_by`/`date_retired`) is after the merge, and every provider column (foreign
   keys to `provider`) equal to `P` on rows created after the merge, in any table.
3. Rename `X` to `new_username` (`{username}-central`). Give the new account the original username and `X`'s
   current password hash and salt (the site person keeps logging in as today). `X` loses its password, salt, secret
   question and answer and second-factor properties: if it was
   retired before the merge it is retired again; otherwise it gets a random password with a forced change (the ZL
   Central person, told with the others).

### Reusing an account made by hand (`reuse_account_uuid`)

(My calls.) Case 1 only, and allowed on a `same_person_as` group's earlier row. The site's records move to the reused
account and to its provider; if it has no provider, one is created on its person with the site provider uuid and
role. The site user and person uuids are not attached anywhere, so verify checks the reused account's uuid, and the
closing `check_user_mappings.py` rerun still reports these rows (it reads the merge's mapping file): verify is the
check for them.

### Site uuids already on the target

(My call.) If the site user, person or provider uuid already exists on the target (for example the person was
imported as a patient), the checks fail for that row with the reason, and the run stops before any change: the team
marks it `manual` or sets `reuse_account_uuid`. Every row in the current CSVs has both a user and a provider mapping
(checked 2026-12-28); a row missing either also fails the checks.

### One site at a time (`--site`)

`--site <name>` (dry run, `--apply` and `--verify`) works on that site's rows only. The settings file still lists all
three sites, so the cross-site checks (same `case` for one ZL Central account, `same_person_as` pointing at a real
row) always see every file. Without `--site`, all sites run, in merge order.

- A `same_person_as` group: the earlier site's run creates (or reuses) the account and moves that site's records.
  The later site's run finds that account by the earlier row's site user uuid (or `reuse_account_uuid`) and moves its
  own site's records to it. Running the later site first is a check failure: "run <earlier site> first".
- Different people mapped onto the same ZL Central account from two sites: each site's run handles its own row; the
  ids, not the usernames, tie them to the account, so a case 2 rename in one site doesn't affect the other.
- Output files carry the site name (`fix-plan-cange-<time>.csv`, …).
- Suggested order: Cange, HSN, SSPE (merge order), verifying each before the next; any order works apart from the
  `same_person_as` rule.

### One person in two sites

Rows with `same_person_as`: one new account, made from the earlier site's row (by merge time); both sites' records
move to it. Rows for the same ZL Central account are applied in merge order in one transaction.

### Output (all local, mode 600)

- Dry run: `fix-plan-<time>.csv` (per row: case, accounts, and rows to change per table and column) and
  `fix-plan-<time>.sql` (the statements, with the uuid list loaded from a file rather than inlined).
- Dry run, also `fix-summary-<time>.csv`: one line per row (account), with how much moves, by kind of record
  (patients registered, visits, encounters, encounter providers, obs, orders, medication dispenses, program
  enrollments, other) and by source: "site records (export)" and, for case 2, "since the merge (by date)". The
  screen shows the totals per site and case, with no usernames, so how much case 2 involves can be judged before
  deciding.
- `--apply`: the plan, `fix-changes-<time>.csv` (rows changed per account, table and column), and
  `new-passwords-<time>.csv` (username and temporary password, for the people who hand them out). Passwords are
  never printed.
- Only counts go to the screen.

### Verify (`--verify`, read-only)

For each fixed row: the new account and provider exist with the site uuids, the expected usernames and
`forcePassword`; every (record, column) the export lists for the site user or provider now holds the new account
or provider (or was changed after the merge, reported as such), and none still holds `X` or `P`; for case 2,
nothing after the merge still has `X` or `P`; the swap is done (original username on the new account, `X` renamed);
accounts that must be retired are retired with no password. Writes `fix-verify-<time>.csv`, one line per check, and
exits non-zero on any failure. Then rerun `check_user_mappings.py`: the fixed site users come out OK (same uuid).

## Tests

- Unit tests for parsing and checking the CSVs, the settings, uuid collection from export files, deciding the
  statements per case, and the password hash.
- Integration tests on the MySQL 5.6 test container (`migration/tests/testdb.sh`) with a small schema that has the
  real foreign keys to `users` and `provider`, made-up people, and a made-up export: case 1, case 2, reuse, two
  sites one person, reuse with and without a provider, a site uuid already on the target (checks fail), login state
  moving with the swap, a metadata uuid in an export that must not move, a ZL Central change after the merge that must
  stay (a later `changed_by`, a `voided_by`, an encounter provider added later), a site record created by another
  site user mapped to `X` from a different site (must not move with this row), a rerun after a failure part of the way, verify passing after apply and failing on a broken state.

## Left to the builder

- The exact list of patient-data tables and their parent links, from the importer (`src/`) and the target schema.
- How the database is identified before `--apply`.
- The settings file format.
- How the password hash is computed (match openmrs-core) and how the random password is generated (`secrets`).
- Whether user and provider columns are found from foreign keys at run time (preferred) plus a fixed list for
  columns that have none.

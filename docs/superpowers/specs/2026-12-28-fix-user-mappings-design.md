# Fix wrongly mapped users (HAI-1349): design

Status: built (branch HAI-1349-fix-user-mappings); updated 2026-12-29 to match the review rulings and the user's
decisions. Ticket: HAI-1349 (epic HAI-1080). Finder: HAI-1348,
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
- Safe to run again after a failure part of the way through: each group (one person, see "One person in two
  sites") is one transaction, and a rerun finds what is already done.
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

- Python 3.9+ (for `zoneinfo`), standard library only, like the other tools. It talks to MySQL only through a
  `mysql` command given on the command line (for example `docker exec -i -e MYSQL_PWD mysql56 mysql -u root openmrs`,
  or the same behind `ssh` on production; never a password on the command line), the way `migration/` does. MySQL 5.6: no JSON functions, no window functions, no CTEs.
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
   (one transaction per group, checks first, safe to rerun) and `--verify` (read-only). Same model as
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
- A settings file (INI), one section per site, since `same_person_as` and case 2 need every site in one run.
  - Per site, required: `csv`, `exports` (directories, comma separated), `merge_time` (UTC: Cange
    2026-10-22T21:47Z, HSN 2026-12-10T02:18Z, SSPE 2026-12-21T23:54Z), `facility` (the site's facility location
    uuid, given to the new account as its allowed visit location).
  - Per site, optional: `retired_log` (the merge's `logs/mapped-users-retired-on-target-<Site>.csv`, column
    `target_uuid`: the accounts the merge reactivated; Cange has none), `user_mappings` and `provider_mappings`
    (step 08's mapping files; needed for every site merged after a case 2 row's site).
  - `[general]`: `server_timezone` (default `America/New_York`, always used for ZL Central; database dates are server-local wall clock,
    and the zone observes daylight saving time, so never a fixed offset), `acting_user` (default `admin`; recorded as
    creator / changed_by / retired_by of everything the tool writes), `merges` (every merge into ZL Central, in
    order, including merges with no section; required for case 2).
  - An unknown key, in a site section or in `[general]`, stops the run.
- `--mysql '<command>'`.

### Checks before any change (the whole run stops on any failure, nothing changed)

Without the database:

- Every row has `case` = `1`, `2` or `manual`; ids are uuids, and the five ids are set on every case 1 and 2 row;
  the CSV has the expected columns. Case 1 needs `new_username` or `reuse_account_uuid`.
- `same_person_as` names another site (not the row's own) whose file has a row for the same ZL Central account.
  A `same_person_as` group (one person) has one `case` and at most one row per site.
- A case 1 `new_username` is not used by two people (rows of different groups, any site, letter case ignored): the
  dry run rolls each group back, so it could not see the clash.

Against the database:

- Every `central_user_uuid` / `central_provider_uuid` exists on the target and belongs to the same person; the site
  user's export file exists and its person uuid is `site_person_uuid` (found through an index of the export tree,
  built once per site).
- The site's user, person and provider uuids are not on the target (except the account this tool made for the row
  on an earlier run).
- `new_username` is free on the target (or already belongs to this row's account, from an earlier run).
- `reuse_account_uuid` exists, case 1 only.
- The acting user exists; every configured `retired_log` is readable and has `target_uuid`.
- One ZL Central account and several groups: at most one case 2 group per account (another case 2 row must be
  linked with `same_person_as` or marked `manual`); any number of case 1 groups beside it.
- Case 2 only where:
  - X has been logged into since the merge;
  - X still has a password and salt (the swap copies them);
  - `<X's username>-central` is free;
  - `[general] merges` lists the row's site, every later merge has a section, and every later site has
    `user_mappings`, `provider_mappings` and `exports`;
  - X is in no `retired_log` other than those of the row's own `same_person_as` group's sites. A site whose log
    lists X reactivated X in its merge and copied its own site person's password, secret question and second
    factor onto it (migration step 15, HAI-1321/1334/1335), so X's password may be that other person's, and X's
    work since then may be theirs. Such a row is refused ("reactivated by the <site> merge, which copied that
    person's password; mark manual").
- The database: `--apply` needs `--confirm-db <name>`, equal to the connected database (`SELECT DATABASE()`), and
  every run prints `connected database: <name>` before it runs anything. (No global-property or row-count check:
  the copy and production hold the same data.)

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

Encounter providers have no uuid in the export: they are matched through their encounter's uuid, the encounter role
and `date_created` (not the provider: on the target it is `P` or already the new provider). The `patient` row is
matched through its person's uuid, with both the patient's and the person's audit pair from the export. Export dates
are converted to server-local time with the server time zone (DST-aware), never a fixed offset.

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
   only where the export shows the site user in it. `changed_by` (and any audit column of an address, which has no
   uuid in the export) also needs the record's matching date to still equal the export's (within the importer's 1
   second audit-date tolerance). An encounter provider (no uuid in the export) matches by encounter, role and a
   window instead (2026-12-30; narrowed from 2 days to 10 hours on 2026-12-31): `date_created` no later than its site's merge time + 10 hours, server-local, for
   `provider_id` and `creator` (`changed_by` keeps the 1 second date). Imported rows keep their source dates or are
   stamped during the merge, so a date the import shifted still moves; one added on ZL Central later stays. Changing
   an encounter's provider in OpenMRS voids the old row and adds a new one: an imported row voided on ZL Central
   after the merge still moves (the site person's history; counted as `EPCHANGED`), the new row stays. Encounters
   with more than one non-voided row of the role on `P` inside the window are counted (`EPAMBIG`, all move). `creator` on a uuid-keyed record or the patient row needs
   no date: `creator` and `date_created` never change after the import inserts the row, so the record's uuid and
   `creator = X` already pin it, and a date the import shifted (DST, a stripped midnight) must not leave it behind.
   A provider column (encounter provider, orderer,
   dispenser) moves from `P` to the new provider only where the export shows the site provider. Anything else that
   now says `X` or `P` on a site record was done on ZL Central after the merge, by the ZL Central person, and stays:
   for example a `changed_by` with a later `date_changed`, any `voided_by`, an encounter provider added later.
   Clinical attribution comes first (user, 2026-12-30): after the moves, `CLINLEFT` counts the export's encounter
   providers (inside the window), orderers and dispensers still on `P`; above 0 is a warning on screen, a column in
   the summary and exit 1.
3. If the merge reactivated `X` (it is in the `retired_log` of one of the group's own sites), retire it again and wipe what HAI-1321/HAI-1334/HAI-1335 copied onto
   it: password and salt, secret question and answer, `authentication.secondaryType` and
   `authentication.totp.secret`. (My call:) the site facility the importer added to `X`'s allowed visit locations
   stays, since whether `X` had it before the merge can't be told; the new account gets the site facility.
   Not done when `X` also has a case 2 group: that group's swap decides `X`'s end state (and needs `X`'s password).

### Case 2: the site person used the ZL Central account (login swap)

Assumption (agreed on HAI-1349): after the merge `X` was used by the site person or by the ZL Central person, not
both, since they are unlikely to share a password. Case 2 is chosen only where the site person entered data; an
account with work since the merge both at the site and at the ZL Central person's usual locations is `manual`. So
everything `X` and `P` did after the merge is the site person's, and `X`'s current password is one the site person
knows: either the site password HAI-1321 copied in this person's own site's merge, or one an admin reset for them.
When another site's merge copied its own person's password onto `X`, that does not hold, and the row is refused
(Checks, above).

1. As case 1 step 1, under the temporary username `<X's username>-fixtmp`, with `X`'s current roles as well as the
   site's, and `X`'s login state: the user properties for the second factor, secret question and authenticator app
   (`authentication.secondaryType`, `authentication.totp.secret`), the secret question and answer columns (hashed
   with the salt, so they move together with it), `X`'s allowed visit locations and `defaultLocale`, and `X`'s
   `forcePassword` (the new account's own, set for its random password, is dropped). These are what the site
   person has been logging in with.
2. As case 1 step 2 (the export decides what moves on the site's records). Then, by date, since everything the
   account did after the merge is the site person's (user's decision, 2026-12-29: move only what was added on ZL
   Central after this site's merge, not what later merges imported):
   - every user column (from the database's foreign keys to `users`) equal to `X` whose matching date
     (`creator`/`date_created`, `changed_by`/`date_changed`, `voided_by`/`date_voided`, `retired_by`/`date_retired`)
     is after the merge;
   - only the provider columns that say the provider did something (an allowlist: `encounter_provider.provider_id`,
     `orders.orderer`, `medication_dispense.dispenser`, `fhir_diagnostic_report_performers.provider_id`,
     `appointmentscheduling_appointment_request.requested_by`, and appointments booked since the merge (user,
     2026-12-30): `patient_appointment.provider_id`, `patient_appointment_provider.provider_id`,
     `appointmentscheduling_appointment_request.provider_id`, `appointmentscheduling_appointment_block.provider_id`)
     equal to `P` on rows created after the merge (a table without `date_created` is reported, not moved);
   - not the account tables (`users`, `user_property`, `user_role`, `provider`): the swap handles the accounts;
   - not the records any later merge imported under `X` / `P`: found from each later site's `user_mappings` /
     `provider_mappings` (its users and providers mapped onto `X` / `P`) and its exports, matched as step 2 matches
     (a `creator` by record alone; an encounter provider by encounter, role and that later site's own window,
     its merge time + 10 hours, 2026-12-30). No location filter (offered, not chosen).
   - Reported, never moved (`NODATE` / `SKIP` / `NOFK` lines): user columns with no matching date, provider columns
     not on the allowlist, and audit columns with no foreign key.
   - Before the moves, the encounters that will move are counted by location (`ENCLOC`), for the reviewer to check
     that they are the site's locations (user's request).
3. Rename `X` to `<X's username>-central` (`new_username` is not used for case 2). Give the new account the
   original username and `X`'s current password hash and salt (the site person keeps logging in as today). `X`
   loses its password, salt, secret question and answer, second-factor properties, `forcePassword`,
   `loginAttempts` and `lockoutTimestamp`: if one of the group's own sites' `retired_log` lists it, it is retired
   again; otherwise it gets a random password with a forced change (the ZL Central person, told with the others).
   (`X` in another site's log is refused by the checks, above.)

Order within a case 2 group: create (`-fixtmp`), export moves, since-merge moves, swap, all in the group's
transaction. A rerun after the swap (X already `-central` and the new account there) skips the since-merge moves
and the swap: by then X is the ZL Central person's again.

Case 2 safety:

- `--apply` skips case 2 groups unless `--include-case2` is given; the dry run always shows them. Until a case 2
  group runs, `X` stays reactivated, even where a case 1 group on `X` would retire it.
- The case2 file lists per case 2 group: `end_state` (`reset`, `retired`, `already_swapped`), `later_site` (each
  later site in the exclusion, with the number of its entries excluded), `encounter_location` (name, count),
  `skipped_column` / `nodate_column` / `nofk_column` (with counts) and a `note` for skipped groups.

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
three sites, so the cross-site checks (one case per `same_person_as` group, at most one case 2 group per account,
duplicate `new_username`, `same_person_as` pointing at a real row) always see every file. Without `--site`, all sites run, in merge order.

- A `same_person_as` group: the earlier site's run creates (or reuses) the account and moves that site's records.
  The later site's run finds that account by the earlier row's site user uuid (or `reuse_account_uuid`) and moves its
  own site's records to it. Running the later site first is a check failure: "run <earlier site> first".
- Different people mapped onto the same ZL Central account from two sites: each site's run handles its own row; the
  ids, not the usernames, tie them to the account, so a case 2 rename in one site doesn't affect the other.
- Output files carry the site name (`fix-plan-cange-<time>.csv`, …).
- Suggested order: Cange, HSN, SSPE (merge order), verifying each before the next; any order works apart from the
  `same_person_as` rule.

### One person in two sites

Rows with `same_person_as`: one group, one new account, made from the earlier site's row (by merge time); both
sites' records move to it, each from its own row's `X` / `P`. Each group is one transaction. Rows of one ZL Central
account that are not linked are different people: separate groups, separate transactions, applied in merge
order.

### Output (all local, mode 600)

- Dry run: `fix-plan-<time>.csv` (per row: case, group, and rows to change per table, column and source) and
  `fix-plan-<time>.sql` (the statements, for reading only: the export entries are referenced, not inlined, and are in
  `fix-plan-<time>-entries.tsv`). Every group runs its real statements in a transaction that is rolled back.
- Dry run, also `fix-summary-<time>.csv`: one line per row (account), with how much moves, by kind of record
  (patients registered, visits, encounters, encounter providers, obs, orders, medication dispenses, program
  enrollments, other) and by source: "site records (export)" and, for case 2, "since the merge (by date)". The
  screen shows the totals per site and case, with no usernames, so how much case 2 involves can be judged before
  deciding.
- Case 2: `fix-case2-<time>.csv` (above).
- `--apply`: the plan, `fix-changes-<time>.csv` (rows changed per account, table and column), and
  `new-passwords-<time>.csv` (username, temporary password, status, for the people who hand them out). It is
  written with status `pending` before the script runs, then replaced atomically with `committed` / `not
  committed`. After a mysql failure or a Ctrl-C the tool asks the database which planned new accounts exist (by
  the site user uuid; an account and its password change commit together), so a commit whose DONE line was lost
  still shows `committed`; if the database cannot be asked, `not confirmed`. Passwords are never printed.
- `--apply`, also `fix-log-<time>.csv` and `fix-undo-<time>.sql` (the change log and its undo, below).
- `fix-problems-<time>.txt` (what stopped the run, `<site> <username>: <reason>`), `fix-error-<time>.txt` (a
  traceback after an unexpected error).
- CSVs are UTF-8 with a BOM (for Excel). Output files are created new (never overwritten), mode 600.
- Only counts go to the screen.
- Exit codes: 0 done; 1 problems found (nothing changed), clinical references left on `P` (`CLINLEFT`), or a verify
  check failed; 2 bad command line or wrong
  `--confirm-db`; 3 failed or interrupted part way (finished groups are committed); 4 database or unexpected error,
  or an output file exists; 130 interrupted before anything was written.

### Change log and undo (Task 14, user's request 2026-12-30)

Every data-changing statement writes its rows to `fix_user_mappings_log` in the same transaction (log_id, run_id,
grp, action, tbl, two primary key columns and values, row_uuid, col, old_value, new_value, logged_at): updates and
deletes just before, by `INSERT ... SELECT` with the same `FROM` / `WHERE` (one row per changed column, only where
old and new differ, compared as utf8mb4 bytes); inserts just after, by the new row's key (ids from
`LAST_INSERT_ID()` taken before the log insert changes it, uuids, or the new user's id; the role copy is logged
before as the keys that do not exist yet, then inserted with a plain INSERT of exactly those). Changes use
`@fix_now` (set once per group) instead of `NOW()`, so the log holds the exact values. The run uses REPEATABLE
READ. Primary keys come from `information_schema` (`Schema.primary_keys`); a changed table without one, or with
more than two columns, stops the plan. `--apply` creates the table (before the first transaction: DDL commits);
a dry run uses a TEMPORARY table, counts its rows per label (`LOGROWS`: screen and summary `log_rows`) and leaves
nothing. After an apply (also a failed or interrupted one) the run's rows go to `fix-log-<time>.csv` (secrets
redacted: `users.password`, `salt`, `secret_question`, `secret_answer`, `authentication.*` properties) and
`fix-undo-<time>.sql`: one transaction in reverse log order, values as hex literals, each statement guarded so a
row changed since is skipped and reported (`UNDO` lines, `UNDO-TOTAL`), ending in `ROLLBACK` until the reader
changes it to `COMMIT`. `--write-undo <run id>` rewrites both from the table (read-only). Lock / unlock are not
logged (their own reversible pair).

Fix round 1 (review rulings): an inserted row is deleted by the undo only if no foreign key references it (checks
from `information_schema` when the file is written; names and attributes also wait for their person); otherwise a
`KEPT` line, and a kept users row is retired (`HAI-1349 undo: account kept, still referenced`). The undo logs its
own changes under `<run id>-undo-<time>` (run_id is VARCHAR(64)). `ON UPDATE CURRENT_TIMESTAMP` columns are set to
themselves in every UPDATE of the fix and the undo. A move of a primary key column is refused at plan time. After a
failed or interrupted apply the screen points to `--write-undo`.

### Lock and unlock users (user's request, 2026-12-29)

`--lock-users --confirm-db <name>` retires every active user except the acting user, `ccIntegrationUser` and the
`--keep` names, with the reason `Temp - HAI-1349 user fix` (users retired for any other reason are left alone);
OpenMRS must then be restarted to end open sessions. While users are locked, new accounts are created locked.
`--unlock-users --confirm-db <name>` un-retires exactly the users with that reason, so the fix's own retires
(`HAI-1349: reactivated by the merge for another person; retired again`) and the migration's `Temp - migrating data`
users stay retired. Counts only on screen, no files.

### Verify (`--verify`, read-only)

For each fixed row: the new account and provider exist with the site uuids, the expected usernames and
`forcePassword`; every (record, column) the export lists for the site user or provider now holds the new account
or provider (or was changed after the merge, reported as such), and none still holds `X` or `P`, matched as apply
matches (so a `creator` still on `X` is a failure whatever its date; encounter providers by the window);
`clinical_left_on_p`: no export entry of an encounter provider, orderer or dispenser still holds `P`; for case 2, nothing `X` / `P` did between the
merge and the swap (the swap time is `X`'s `date_changed`) is still on them, with apply's columns and later-site
exclusion; the swap is done (original username on the new account, `X` renamed); `X`'s end state follows the apply
rules (case 1 skips it when `X` has a case 2 group: "pending case 2" until that group runs, then "decided by case
2"; case 2: retired and wiped, or reset). A case 2 group that has not run shows "case 2 not applied yet" on every
check and counts as passed; a half state fails. A row with no export entries passes with that detail. Verify refuses
the input that `--apply` refuses for case 2 (later-site settings, `X` reactivated by another merge). It runs in one
read-only transaction (the entries go into a session temporary table first). Writes `fix-verify-<time>.csv`, one
line per check, and exits non-zero on any failure. Then rerun `check_user_mappings.py`: the fixed site users come out OK (same uuid).

## Tests

- Unit tests for parsing and checking the CSVs, the settings, uuid collection from export files, deciding the
  statements per case, and the password hash.
- Integration tests on the MySQL 5.6 test container (`migration/tests/testdb.sh`) with a small schema that has the
  real foreign keys to `users` and `provider`, made-up people, and a made-up export: case 1, case 2, reuse, two
  sites one person, reuse with and without a provider, a site uuid already on the target (checks fail), login state
  moving with the swap, a metadata uuid in an export that must not move, a ZL Central change after the merge that must
  stay (a later `changed_by`, a `voided_by`, an encounter provider added later), a site record created by another
  site user mapped to `X` from a different site (must not move with this row), a rerun after a failure part of the
  way, verify passing after apply and failing on a broken state, a `creator` whose date drifted (moves; verify fails
  if it is left on `X`), a later site's import under `X` (excluded from case 2), a case 2 row whose `X` another
  site's merge reactivated (refused), lock and unlock.

## Decided while building

- The patient-data tables and their keys come from the export layout (`exports.py`, after
  `src/services/exporterService.js`); user and provider columns come from the target's foreign keys at run time,
  and audit columns without a foreign key are reported (`NOFK`).
- The database is identified by `--confirm-db` and the printed name.
- The settings file is INI (above).
- The password hash is the legacy salted SHA-512 OpenMRS still accepts; random passwords and salts come from
  `secrets`. A login test on the copy is in the README.
- Left for the trial run on the copy: `SHOW INDEX FROM users` (unique `username`, `system_id`), whether ZL Central
  allows login by `users.email` (the swap does not move it), the allowlisted provider columns present on ZL
  Central, and records the importers dated after the merge.

## Added in Tasks 13 to 15 and the final reviews

The tool's README is the reference for these; in short:

- **Encounter provider window** (Task 13): encounter providers have no uuid in the export, so they match by encounter,
  role and a window (created no later than the row's site `merge_time` + 10 hours, server-local), not by the export's
  date. A date the import shifted still moves; a provider ZL Central added later stays. Case 2's exclusion of later
  sites' records uses each later site's own cutoff.
- **Clinical counts** (Task 13): after each row's moves, `CLINLEFT` counts the export's encounter providers, orderers
  and dispensers still on P (should be 0), `EPLATE` the export encounter providers whose only row on P is after the
  window; either above 0 is a `WARNING` and exit 1. `EPCHANGED` / `EPAMBIG` are reports. `--verify` has
  `clinical_left_on_p`.
- **A row's provider set** (final review 2): every site provider that the row's own site's `provider_mappings`
  maps onto P and that belongs to the row's site person moves like `site_provider_uuid`, and the clinical counts and
  verify cover all of them; another person's provider mapped onto P (not another CSV row's) refuses the row.
  `provider_mappings` is required for every site. A `reuse_account_uuid` equal to any row's X is refused.
- **Appointments** (user ruling 2026-12-30): case 2 also moves the appointments booked for P since the merge
  (`patient_appointment`, `patient_appointment_provider`, `appointmentscheduling_appointment_request.provider_id`,
  `appointmentscheduling_appointment_block.provider_id`).
- **Change log and undo** (Task 14): see above; run ids are at most 40 characters, so `<run id>-undo-<time>` fits
  the log's `run_id`. `ON UPDATE CURRENT_TIMESTAMP` columns are set to themselves by the fix, the undo and
  lock / unlock.
- **Trial check** (Task 15): `trial_check.py` on a trial copy (database name with the word `trial` or `test`) takes
  before / after / undone snapshots into `fixcheck_*` tables (`snapshot estimate` first, read-only), and proves
  after = before + exactly the log (`compare-log`) and undone = before except accounts the undo kept
  (`compare-undo`). `db.discover_schema` ignores `fixcheck_` tables, so the fix never moves rows in them.

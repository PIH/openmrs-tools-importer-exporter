# fix-user-mappings

Fixes users that the site merges mapped onto the wrong ZL Central account, on ZL Central itself.
[HAI-1349](https://pihemr.atlassian.net/browse/HAI-1349). The finder is [`../check-user-mappings`](../check-user-mappings/README.md)
([HAI-1348](https://pihemr.atlassian.net/browse/HAI-1348)); the design is in
[`docs/superpowers/specs/2026-12-28-fix-user-mappings-design.md`](../../docs/superpowers/specs/2026-12-28-fix-user-mappings-design.md).

Before HAI-1347, step 08 of a merge mapped a source user onto an existing ZL Central user with the same username,
even when they were two different people. The site person's records (`creator`, `changed_by`, providers) then
pointed at the other person's account. After the team reviewed the finder's lists, each row has a decision. This
tool carries the decisions out. It runs on a copy of ZL Central first, then on production during downtime.
The person running it reads the plan before applying it.

**The reviewed CSVs, the exports, the plan files and the new-passwords file hold staff data, patient-derived ids
and password material.** Keep them on your own machine (never in this repo, Jira, Confluence, shared drives or AI
tools) and delete them when done. The screen shows counts only: no usernames, passwords or hashes.

Python 3.9 or later (for `zoneinfo`), standard library only. MySQL 5.6 SQL only.

## What it does

`X` below is the ZL Central account the merge mapped the site person onto, `P` its provider.

| `case` | Meaning | What the tool does |
| --- | --- | --- |
| `1` | The site person did not use X afterwards. | Creates the site person's own account (username `new_username`, the site's user, person and provider uuids, a random password, forced to change at first login), or reuses one (below). Moves the site's records from X / P to it, **only where the site's export says the record held the site user / provider**. `changed_by`, `voided_by` and `retired_by` move only where the record's matching date still equals the export's (1 second tolerance), so a later edit by the ZL Central person stays; so do addresses, which have no uuid in the export. Encounter providers (no uuid in the export either) match by encounter, role and a **window**: created no later than the site's merge time + 10 hours (server-local), so a date the import shifted (DST, a stripped time) still moves, and a provider someone added on ZL Central to the same encounter later stays. An imported encounter provider that ZL Central changed after the merge (OpenMRS voids the old row and adds a new one) still moves: it is the site person's history, and the new row stays. `creator` (and `date_created`) never change after the import, so a `creator` moves by its record alone, even if the import shifted its date. If the merge had reactivated X (it is in the site's `retired_log`), X is retired again and its password, salt, secret question and second factor are wiped (they were copied from the site person). |
| `2` | The site person has been logging in as X since the merge. | Does case 1's work, then **swaps the logins**: the new account gets the original username and X's current password, salt and second factor (the site person logs in as before); X is renamed `<username>-central` and loses them (retired again if it was retired before, otherwise given a random password with a forced change). Also moves what X / P did after the merge (see Case 2 safety). |
| `retire` | Nothing imported carries the site user or provider (the site's export has no record of them), but the merge reactivated X for the site person (X is in the row's own site's `retired_log`): it un-retired X and copied the site person's password, salt, secret question and answer and second factor onto it. | Only retires X again and wipes those (the same SQL, retire reason and log as case 1 for a reactivated X). No account is created or reused, nothing moves, no provider changes. Refused (below) when there is something to move or nothing to retire. |
| `manual` | Not decided by the rules. | Listed and skipped. Fix by hand. A row with no export records whose X the merge did not reactivate needs no fix: mark it `manual`. |
| empty or anything else | Not reviewed. | A problem: nothing runs until every row has a case. |

Other columns:

- `new_username`: the new account's username (case 1 without `reuse_account_uuid`; must be empty for `retire`).
  Two people (rows not linked by `same_person_as`, in any site) may not have the same `new_username`, letter case
  ignored: that stops the run before the database is touched. Case 2 does not use it: the new account gets the
  original username and X becomes `<username>-central`.
- `reuse_account_uuid`: case 1 only (a `retire` row with `new_username` or `reuse_account_uuid` is the problem
  "retire creates no account; leave new_username and reuse_account_uuid empty"). An account someone already made
  by hand for the site person; records move to it and its provider (one is created on its person if it has none).
  Nothing new is created. Note that `check_user_mappings.py` still reports such rows (it reads the merge's mapping
  file); `--verify` is the check. Sanity check: the reused account's username must look like the row's `username` (letters and digits, letter
  case ignored: one contains the other, or a similarity of at least 0.6, e.g. `rjeanty` and `rojeanty`);
  otherwise the checks stop with a problem, which usually means the wrong uuid was pasted. A
  `reuse_account_uuid` that is the `central_user_uuid` (X) of any row is refused before anything runs: the fix may
  retire and wipe X, which would take the login away from the account meant for the site person.
- `same_person_as`: the site (lowercase, e.g. `hsn`) where the same person has a row for the same ZL Central
  account. The rows form one group: the earliest merge's run creates (or reuses) the account and the later site's
  run moves its own records to it. Linked rows must have the same `case`, `same_person_as` must name another site,
  and a group has at most one row per site. Running the later site first is refused ("run <site> first").
- The five uuid columns, all required on every case 1 and 2 row: `central_user_uuid`, `central_provider_uuid`
  (X and P on ZL Central), `site_user_uuid`, `site_person_uuid`, `site_provider_uuid` (the site's own, from the
  export). The site's uuids must not exist on ZL Central yet (except on an account this tool made on an earlier run).
  A `retire` row needs `central_user_uuid`, `site_user_uuid` and `site_person_uuid`; give the two provider uuids too
  when the site person had a provider (they are checked like case 1's, and the provider set below counts toward
  "export records").
- `username` is the label in messages. Any other column is ignored. The columns come from the name tables the
  finder's review produced; Excel "CSV UTF-8" (BOM, CRLF) is fine.

**When `retire` is refused.** A `retire` row stops the run (a problem, like the input problems; `--verify` refuses
the same input) when:

- the site's export has any record of the row's site user or of any provider in its provider set (below): "has
  <n> export record(s) to move; use case 1 or 2" (the same entries the moves collect; `check_user_mappings.py`'s
  `site_export_records` column counts them the same way);
- X is not in the `retired_log` of the row's own site (a site with `retired_log = none` reactivated nobody): "X was
  not reactivated by this merge; nothing to retire (mark manual)";
- X has logged in since the merge (its `lastLoginTimestamp` is after the merge of the row's group owner's site):
  "X has logged in since the merge; retiring it would lock that person out (decide case 2 or manual)";
- the row has no `site_provider_uuid` but the site's `provider_mappings` has a provider whose
  `mapped_to_existing/<uuid>_provider.json` is the row's site person (its records would be missed by the first
  rule): "the site person has a provider in provider_mappings; fill site_provider_uuid / central_provider_uuid".

**X shared with other rows.** X is retired and wiped once per run. A `retire` row adds nothing when X has a case 2
row (the swap decides X, as for case 1 rows), when a case 1 row of the same run retires X (X in its own site's
`retired_log`), or when another `retire` row of the run already does; it still counts as a retire row in the
summary. Run again, the retire finds X already retired and wiped and changes nothing (0 log rows).

Records move only where the site's export files say so. Nothing moves by name, and nothing moves by date except
what a case 2 account did after the merge.

**A row's provider set.** Step 08 mapped every provider of a site person onto P, so a site person with two provider
records had both imported onto P, and only one of them is the row's `site_provider_uuid`. For each row the tool
reads its own site's `provider_mappings` and finds every site provider mapped onto the row's
`central_provider_uuid`:

- one whose `mapped_to_existing/<uuid>_provider.json` names the row's `site_person_uuid` joins the row's provider
  set: its encounter providers, orders and dispenses move to the new provider exactly like `site_provider_uuid`'s,
  are logged, and are counted by `CLINLEFT`, `EPLATE`, `EPAMBIG` and `--verify`;
- one that is the `site_provider_uuid` of another CSV row of the same site (any case, `manual` too) is left to that
  row;
- any other (another person, or no `_provider.json`) stops the run with the problem "another site provider is
  mapped onto the same Central provider; mark manual or fix the mapping".

The clinical references matter most: the provider on an encounter, the orderer on an order, the dispenser on a
dispense. After each row's moves the run counts the export's clinical references still on the wrong provider
(`CLINLEFT`; encounter providers inside the window only), for every provider of the row's provider set (above), so 0
means none is left on P from any site provider mapped onto it. They should be 0: any other number goes into the summary
file (`clinical_left_*` columns), the screen shows a `WARNING` with the count, and the run exits 1 (the other groups
still run). It also counts, before the moves, imported encounter providers voided on ZL Central since the merge
(`EPCHANGED`, moved with their history) and encounters with more than one matching provider row of the role inside
the window (`EPAMBIG`, all moved; should be about 0): summary columns `encounter_providers_voided_since_merge` and
`encounters_with_several_provider_rows`, and one screen line. Neither is an error. After the moves it counts the
export's encounter providers left on P because their only row on P was created after the window (`EPLATE`,
summary column `encounter_providers_after_window`). Above 0 is treated like `CLINLEFT`: a `WARNING` naming the sites
(printed after the `CLINLEFT` one) and exit 1. These are almost always the site's: that site's import did not finish
within 10 hours of its `merge_time`, or `merge_time` is wrong (below); only rarely did ZL Central add them later (a
change on ZL Central leaves the voided imported row inside the window, which moves).

CLINLEFT = 0 means the moves did what they were told, not that attribution is right: the real coverage check is
`--verify` (`export_entries_moved` with its `not_found` / `changed_after_merge` counts) together with `EPLATE`.

## Settings file

One INI file for all three merges, since `same_person_as` and case 2 need to see every site. Relative paths
resolve against the settings file's folder. Use your own paths for `<archive>` and `<cleanup>`.

```ini
[general]
; the server's time zone (default America/New_York; always use it for ZL Central): database dates are server-local wall clock, and it observes daylight saving
; time (UTC-4 in summer), so this is a zone name, never a fixed offset
server_timezone = America/New_York
; the account (default admin) recorded as creator / changed_by / retired_by of everything the tool writes
acting_user = admin
; every merge into ZL Central, in order, including merges with no section. Optional, but required when any case 2 row is
; selected; every later merge also needs a section below, so its records can be left alone.
merges = cange,hsn,sspe

[cange]
csv = <cleanup>/cange-user-mapping-review.csv
exports = <archive>/cange/exports
merge_time = 2026-10-22T21:47Z
facility = 328f68e4-0370-102d-b0e3-001ec94a0cc1
; Cange ran before HAI-1321, so its merge reactivated no accounts
retired_log = none
; step 08's mapping files (Cange's were rebuilt with ../check-user-mappings/rebuild_mappings.py)
user_mappings = <archive>/cange/mappings/user_mappings.csv
provider_mappings = <archive>/cange/mappings/provider_mappings.csv

[hsn]
csv = <cleanup>/hsn-user-mapping-review.csv
exports = <archive>/hsn/exports
merge_time = 2026-12-10T02:18Z
facility = 97c241a0-eaec-11e5-a837-0800200c9a66
retired_log = <archive>/hsn/logs/mapped-users-retired-on-target-HSN.csv
user_mappings = <archive>/hsn/mappings/user_mappings.csv
provider_mappings = <archive>/hsn/mappings/provider_mappings.csv

[sspe]
csv = <cleanup>/sspe-user-mapping-review.csv
exports = <archive>/sspe/exports
merge_time = 2026-12-21T23:54Z
facility = 209c84cf-4cd7-4908-a946-030499c1ff75
retired_log = <archive>/sspe/logs/mapped-users-retired-on-target-SSPE.csv
user_mappings = <archive>/sspe/mappings/user_mappings.csv
provider_mappings = <archive>/sspe/mappings/provider_mappings.csv
```

- Per site, required: `csv`, `exports` (several directories separated by commas), `merge_time` (UTC,
  `YYYY-MM-DDTHH:MMZ`; the time the merge imported the users, also the "since the merge" boundary for case 2.
  Encounter providers match only when created no later than `merge_time` + 10 hours, so the site's whole import must
  finish within that window; the real merges each took under 8 hours, so it covers them), `facility` (the site's facility location uuid; the new account gets it as its allowed visit
  location), `provider_mappings` and `retired_log` (both below). Optional: `user_mappings`. An unknown key stops the run.
- `retired_log`: the merge's `logs/mapped-users-retired-on-target-<Site>.csv` (needs a `target_uuid` column). It
  says which accounts the merge reactivated. Required, so a forgotten file cannot leave a reactivated account
  holding the site person's password; write `retired_log = none` for a merge that reactivated none (Cange, which ran
  before HAI-1321).
- `user_mappings` and `provider_mappings`: step 08's files with the `*.manual.csv` lines merged in.
  `provider_mappings` is required for every site: it gives each row's provider set (above); a file that is missing
  is the problem `<site>: provider_mappings not found`. Each row's `site_provider_uuid` must be mapped onto its own
  `central_provider_uuid` there, or the row is a problem (a uuid mistyped or copied from another row). Both are needed for **every site merged after a case 2 row's
  site**, as are that site's `exports`: case 2 must not move the records a later site imported under X / P.
- `[general] merges` must list every site section, in merge order. `[general]` knows only `server_timezone`,
  `acting_user` and `merges`; an unknown key stops the run.
- A value with a backslash (in a CSV, an export or the settings) stops the run before anything changes
  (`stopped: ValueError`, exit 4): its meaning in SQL depends on the server's settings. Fix the value.

## Running it

`--mysql` is the command that runs `mysql` on the ZL Central database. The tool adds `-N -B` and the character
set, and splits the command like a shell would without running a shell. Examples:

```
--mysql "docker exec -i mysql56 mysql -u root openmrs"                       # local copy in Docker
--mysql "ssh <prod-host> mysql -u <user> openmrs"                            # production (run by you)
```

**Never put the password on the command line** (`-p<password>` shows in `ps` and your shell history). Where the
password goes depends on where `mysql` runs, because an exported variable stays on the machine that exports it:

- Plain local `mysql`: `export MYSQL_PWD=...` first, or `--defaults-extra-file=<file, mode 600>` as the first option.
- Docker: `docker exec -i -e MYSQL_PWD mysql56 mysql ...` (passes your exported variable in), or a
  `--defaults-extra-file` whose path is **inside the container**.
- ssh: `MYSQL_PWD` does **not** reach the remote `mysql`. Keep the password in `~/.my.cnf` (mode 600) on the remote
  host, or use `--defaults-extra-file=<path on the remote host>`.

The database user needs SELECT, INSERT, UPDATE and DELETE on the OpenMRS tables, **CREATE TEMPORARY TABLES**
(the export entries go into a session temporary table; verify needs it too) and, for `--apply`, **CREATE** (the
first apply creates the change log table, below). Every run first prints
`connected database: <name>`: check it is the one you mean.

### One site at a time

Order: Cange, then HSN, then SSPE. `--site <name>` limits the dry run, apply and verify to that site's rows. The
other sites' CSVs are still read for the cross-site checks.

1. **Dry run** (default; every group runs in a transaction that is rolled back):

   ```
   ./fix_user_mappings.py --settings settings.ini --mysql "..." --site cange
   ```

   Read the files it writes (below): the problems file if it stops with exit 1, otherwise the summary, the plan
   CSV and, for case 2, the case2 file. Fix the CSV or settings and rerun until it reports no problems. The screen
   shows per site and case the groups, rows and records moved; `retire` rows and `manual` rows are counted on lines
   of their own.
   A dry run runs the real UPDATEs and then rolls them back, so it holds row locks while it runs: on production,
   dry-run only in the downtime. Its counts can differ from the apply's for groups that share one ZL Central
   account: each dry-run group is rolled back before the next one starts, so it still sees the records an earlier
   group would have moved.
2. **Apply**, naming the database you mean (it must equal the connected database, or nothing is changed):

   ```
   ./fix_user_mappings.py --settings settings.ini --mysql "..." --site cange --apply --confirm-db openmrs
   ```

   Each group is its own transaction, so a failure part way leaves the finished groups committed (exit 3).
   A rerun finds what is done. Case 2 groups are skipped unless you add `--include-case2`.
3. **Verify right away**, with the same `--site` (and the same settings):

   ```
   ./fix_user_mappings.py --settings settings.ini --mysql "..." --site cange --verify
   ```

   Read-only. Checks per row: `account_exists`, `provider_exists`, `usernames`, `force_password`,
   `export_entries_moved`, `nothing_left_on_x`, `clinical_left_on_p` (no export entry of the encounter provider,
   orderer or dispenser still holds P, encounter providers matched by the same window as the apply; the detail
   has the counts per table), `since_merge_moved` (case 2) and `retired_and_wiped`. A `retire` row has only
   `no_site_account` (no account has the site user uuid); `retired_and_wiped` (X retired, password, salt and
   secret question and answer empty, no second-factor properties; `decided by case 2` / `pending case 2` when X has
   a case 2 row) is checked once per group, on its first selected row (as for the other cases): of `retire` rows linked by
   `same_person_as`, only the earliest site's row shows it, or with `--site` that site's row. Run it soon after the apply: once the person changes their password (`forcePassword` goes away) or
   either account is edited again, some checks fail for good reasons. A case 2 row that has not run shows `case 2
   not applied yet` in every check and counts as passed: **exit 0 does not mean case 2 ran**. Read the screen line
   "N row(s): case 2 not applied yet".
4. Rerun `check_user_mappings.py` for the site: it should no longer list the fixed rows (except `reuse` rows,
   see above, and `retire` rows: the mapping onto X stays, with nothing imported under it).
5. Next site.

### Production

Do the same on production in a downtime, after a trial on a copy. Steps:

1. Back up the database.
2. Lock the users, then **restart OpenMRS** (retiring users does not end sessions that are already open):

   ```
   ./fix_user_mappings.py --settings settings.ini --mysql "..." --lock-users --confirm-db openmrs [--keep <username> --keep <username> ...]
   ```

   It retires every active user except `acting_user`, `ccIntegrationUser` and the `--keep` names, with the reason
   `Temp - HAI-1349 user fix`. New accounts made while users are locked are created locked too.
3. For each site: dry run, apply, verify (as above). Case 2 rows run only with `--apply --include-case2`, in the
   same downtime: read the dry run's case2 file first (end state, later sites, encounter counts by location,
   skipped columns), then apply with `--include-case2` and verify. The later sites' `user_mappings`,
   `provider_mappings` and `exports` must be in the settings before the first case 2 apply. If a case 2 group is
   skipped, X stays reactivated and **active after the unlock** (the person who should not use it can log in).
   New accounts are created locked while users are locked; the unlock in step 4 activates them.
4. `--unlock-users --confirm-db openmrs`. It un-retires only the users the lock retired; accounts the fix retired
   and the migration's `Temp - migrating data` users stay retired. The unlock itself needs no restart, but restart anyway
   afterwards: the fix changed users, providers and `creator` columns directly in SQL, so caches and the search
   index are stale until then.
5. Afterwards: restart OpenMRS and rebuild the search index, run a full PETL refresh, and tell each person their
   username and temporary password (from the new-passwords files, one per site run, `new-passwords-<site>-<time>.csv`
   with `--site`; they must change it at first login).

Lock and unlock print counts only and write no files.

### Test a login first

On the local copy, before production, because newer OpenMRS core versions may re-encode the legacy SHA-512 hash on
login. Look for: the login works, the stored hash changes at the first login, and a second login still works.

- Case 1: log in with the new account and its temporary password from the new-passwords file. OpenMRS should force
  a password change.
- Case 2: you do not know the person's current password. On the copy, **before the apply**, set a known password on
  the ZL Central account X and turn off its 2FA (delete its `authentication.secondaryType` and
  `authentication.totp.secret` user properties). After the apply, log in with the plain username and that password
  (the swapped account). Also log in as `<username>-central` with its generated password if X was reset (not
  retired).

## Case 2 safety

A case 2 swap changes who owns an account that people use today, so it is slow to undo. Be careful with every row.

- `--apply` skips case 2 groups unless `--include-case2` is given. They show in the dry run, and a skipped group is
  noted in the case2 file.
- Until a case 2 group runs, X stays reactivated (not retired), even when a case 1 row on the same account would
  retire it; the swap decides X's end state. X is retired again if the `retired_log` of the row's own site (or of a
  site linked to it by `same_person_as`) lists it, otherwise it is reset (random password, forced change, renamed
  `-central`).
- **X in another site's `retired_log` refuses the row** ("reactivated by the <site> merge, ... mark manual"): that
  merge copied its own site person's password, secret question and second factor onto X (migration step 15), so
  the swap would give that person's password to the case 2 person, and X's work since then may be that person's.
  `--verify` refuses the same input.
- A case 2 row needs X to have logged in since the merge, a password still on X, and `-central` free as a name.
- What case 2 moves, besides the export-driven records: user columns equal to X (`creator`, `changed_by`,
  `voided_by`, `retired_by`) on rows whose matching date is after the merge, and provider
  columns equal to P on rows created after the merge, in any table. It **excludes the records that later sites
  imported** (that is why later sites' mappings and exports are required), matched as the export moves match: a
  later site's encounter provider by encounter, role and that site's own window (created no later than its merge
  time + 10 hours; the cutoff is loaded in place of the entry's date, so the entries file shows it).
- Provider columns move only where they mean "who did it" or "booked for": `encounter_provider.provider_id`,
  `orders.orderer`, `medication_dispense.dispenser`, `fhir_diagnostic_report_performers.provider_id`,
  `appointmentscheduling_appointment_request.requested_by`, and appointments booked since the merge:
  `patient_appointment.provider_id`, `patient_appointment_provider.provider_id`,
  `appointmentscheduling_appointment_request.provider_id` and `appointmentscheduling_appointment_block.provider_id`.
  One of these on a table without `date_created` is not moved and shows as `nodate_column`. Provider columns for
  standing set-up (provider attributes, provider schedules, appointment unavailability, queue entries, room maps)
  are never moved and show as `skipped_column` in the case2 file.
- The case2 file (`fix-case2-<time>.csv`: `site, username, item, name, count`) lists per case 2 group:
  `end_state` (`reset`, `retired` or `already_swapped`), `later_site` (each later site whose records are
  excluded; `count` is the number of that site's export entries excluded, 0 when it mapped nobody onto X / P),
  `encounter_location` (the encounters X created since the merge, counted by location name: check that
  these are the site's locations), `skipped_column` / `nodate_column` / `nofk_column` (columns that were not
  moved, with counts) and `note`. With `--site`, a group's lines carry the group owner's site and username, so a
  later site's file can show the owner's site.
- **One ZL Central account mapped from several sites**: at most one case 2 group per account; another case 2 row
  on it must be linked with `same_person_as` or marked `manual`. Case 1 rows on the same account are fine: the swap
  decides the account's end state, and those case 1 rows keep X untouched.

## Limits

- Two site providers that were both mapped onto P, on the same encounter and role, cannot be told apart on ZL
  Central: both rows move to the row's new provider (very rare; such encounters are counted in `EPAMBIG`). The
  providers of a row's provider set all move to the one new provider (`site_provider_uuid`).
- A replacement encounter provider that ZL Central added within 10 hours of the merge falls inside the window and
  moves with the imported row.
- verify, like CLINLEFT, counts an export entry as still on X / P when any row of it inside the window still holds
  X / P, even if another of its rows was moved; it counts it as moved only when none is left and one holds the new
  account or provider.

## Change log and undo

Every row the fix changes is recorded in the table `fix_user_mappings_log` on ZL Central, in the same transaction
as the change: a group's log rows commit or roll back with it. A backup taken just before is still the safest undo;
the log is for finding out later what changed, and for undoing one run.

| Column | Holds |
| --- | --- |
| `log_id` | Order of the changes |
| `run_id` | The run: its time stamp as in the file names, plus `-<site>` with `--site` (shown on screen as `run id:`); an undo's rows have `<run id>-undo-<time>` |
| `grp` | The COUNT label: the group key (owner's site user uuid), or `<key>:<site>` for a later `same_person_as` row |
| `action` | `update`, `insert` or `delete` |
| `tbl`, `pk1_col`, `pk1_val`, `pk2_col`, `pk2_val` | The row, by its primary key (two columns for `user_property` and `user_role`) |
| `row_uuid` | The row's uuid, where the table has one |
| `col`, `old_value`, `new_value` | update: one log row per changed column, with the value before and after (only where they differ). delete: the deleted `user_property` value. insert: `NULL` for a whole row (person, name, attribute, user, role, provider); a `user_property` insert has its value |
| `logged_at` | The group's time (`@fix_now`), which is also what the changed rows get as `date_created` / `date_changed` / `date_retired` |

An update or delete is logged just before it, by `INSERT ... SELECT` with the same `FROM` / `WHERE`, so the old
values are the ones it replaced; an insert is logged just after it, by the new row's key. The run uses REPEATABLE
READ so the rows read for the log stay locked until the change. A table the fix would change with no primary key,
or one of more than two columns, stops the plan (`stopped: ValueError`), and so does a move of a column that is
part of its table's primary key. Values are stored as text (dates as `YYYY-MM-DD HH:MM:SS`) in utf8mb4. A
`TIMESTAMP ... ON UPDATE CURRENT_TIMESTAMP` column (for example `chartsearch_history.last_searched_at`) on a table
the fix or the undo updates is set to its own value in that UPDATE, so MySQL does not change it behind the log.

A dry run writes the same rows into a temporary table, so it leaves nothing behind; the screen shows
`change log: N row(s) would be written` and the summary's `log_rows` column has them per row. After an `--apply`
(also after a failure or Ctrl-C part way, for the groups that committed) the run's rows are read back and written to:

- `fix-log-<time>.csv`: all columns, with `old_value` / `new_value` shown as `(secret)` for `users.password`,
  `salt`, `secret_question`, `secret_answer` and user properties named `authentication.*`. The table keeps the real
  values (the undo needs them).
- `fix-undo-<time>.sql`: the undo script (holds password hashes: do not share).

**Who can read the log table, and for how long.** `fix_user_mappings_log` holds, as old or new values, the password
hashes and salts the case 2 swap copied, the secret questions and answers, and the wiped `authentication.*`
properties (TOTP secrets), besides usernames and patient record uuids. Anyone who can `SELECT` from the ZL Central
database can read it: in practice the database admins and the OpenMRS application's database account (which usually
has every privilege on the database). Keep it that way: give no reporting or read-only account (for example PETL or
an analyst) access to this table. Once the undo window has passed (the fix is accepted and no undo will be run),
remove the secrets, which also makes those rows impossible to undo:

```sql
UPDATE fix_user_mappings_log SET old_value = NULL, new_value = NULL
 WHERE (tbl = 'users' AND col IN ('password', 'salt', 'secret_question', 'secret_answer'))
    OR (tbl = 'user_property' AND pk2_val LIKE 'authentication.%');
```

or drop the table (`DROP TABLE fix_user_mappings_log;`) once nobody needs the record of what changed. Copies stay
elsewhere: the binary log (if enabled, until it is purged), every backup taken since the apply, and any replica or
change-data-capture consumer of the database. Let those expire under their normal retention, or purge them, and do
not restore such a backup anywhere it would be read by people who should not see the values.

`--write-undo <run id>` writes both again for any earlier run, from the table (read-only, like `--verify`;
`--confirm-db` is checked if given): `fix-log-of-<run id>-<time>.csv` and `fix-undo-of-<run id>-<time>.sql`.
After an apply that failed or was interrupted, the screen says to run it again later: groups may still commit
after the tool has read the log (for example over ssh).

**Undo a run**: run the undo file with the same `--mysql` command, `<mysql command> -N -B < fix-undo-<time>.sql`.
It is one transaction, in reverse log order, and ends in `ROLLBACK`, so the first run changes nothing: read its
lines, then change the last line to `COMMIT;` and run it again. Each statement changes a row back only if it still
holds what the run left there (an update: the column still has the new value; an insert: the row is still there
with its uuid and value; a delete: no row has taken its key); otherwise the row is skipped. After each statement a
line `UNDO <first log_id> <last log_id> <action> <table> <column> <rows expected> <rows changed>`; fewer rows
changed than expected means rows were skipped (changed since the run). The last line is
`UNDO-TOTAL <expected> <changed>`. Values are written as hex literals.

A row the run inserted (the new account's person, names, phone, user, roles, properties, provider) is deleted only
if no foreign key references it now. The checks come from the foreign keys when the file is written, so before
using an old undo file, write it again with `--write-undo` (a foreign key added since would otherwise stop the
script with an error, changing nothing). A referenced row stays, with a line
`KEPT <table> <key> still referenced: <table.column, ...>`; a kept account (users row) is retired with the reason
`HAI-1349 undo: account kept, still referenced` (by `acting_user`). A person's names and phone stay while the
person stays (for example because the kept account uses it). So an account that has been used since keeps its
records made since, while everything the run moved goes back to X / P.

The undo records its own changes in `fix_user_mappings_log` in the same transaction, with the run id
`<run id>-undo-<time it ran>` (shown in the line `UNDO-RUN`), so a later reader sees that it ran and what it
changed. Undo runs from newest to oldest: undo a later run (or a later site) before an earlier one. Restart OpenMRS
afterwards.

**Undo after an unlock.** When X was locked (`--lock-users`) during the apply, the run logged X's lock reason as
the old `retire_reason`, so the undo puts X back retired with the lock reason. If `--unlock-users` ran before the
undo, X is then still retired: run `--unlock-users` again after the undo (it un-retires only the users with the lock
reason).

Not logged: `--lock-users` / `--unlock-users` (their own reversible pair: the lock reason marks exactly the users
they retired), the session temporary table `fix_entry`, and the log table itself.

A run id is at most 40 characters (the time stamp plus `-<site>`), so the undo's `<run id>-undo-<time>` fits the
log's `run_id` column: an apply whose run id would be longer stops before anything runs (exit 2). `--write-undo`
refuses an undo's own run id. `--lock-users` / `--unlock-users` keep `ON UPDATE CURRENT_TIMESTAMP` columns of
`users` as they are, like the fix.

## Trial check

`trial_check.py` proves, on a **trial copy** of ZL Central, that the change log holds exactly what an apply changed
and that the undo gives back exactly the before state. It refuses (exit 2) unless the connected database is
`--confirm-db` **and** its name has `trial` or `test` as a word (start or end of the name, or between `_` / `-`:
`zl_fix_trial`, `fixum_test`; not `latest_prod` or `contest_db`); never run it on production. It writes only its own
tables, named `fixcheck_*`, in that database (`drop` removes them); the fix itself ignores them.

```
./trial_check.py snapshot estimate settings.ini --mysql "..." --confirm-db zl_fix_trial   # read-only: rows, size
./trial_check.py snapshot before settings.ini --mysql "..." --confirm-db zl_fix_trial
./fix_user_mappings.py --settings settings.ini --mysql "..." --apply --confirm-db zl_fix_trial ...   # note "run id:"
./trial_check.py snapshot after  settings.ini --mysql "..." --confirm-db zl_fix_trial --run <run id>
./trial_check.py compare-log     settings.ini --mysql "..." --confirm-db zl_fix_trial --run <run id>
# run fix-undo-<time>.sql with its last line changed to COMMIT;
./trial_check.py snapshot undone settings.ini --mysql "..." --confirm-db zl_fix_trial --run <run id>
./trial_check.py compare-undo    settings.ini --mysql "..." --confirm-db zl_fix_trial --run <run id>
./trial_check.py drop                         --mysql "..." --confirm-db zl_fix_trial
```

(`--settings settings.ini` works too.) One apply between `before` and `after`: a second run needs a new `before`
(`drop`, then start again; `snapshot before` never overwrites one).

**Locking on the trial copy.** `--lock-users` / `--unlock-users` change `users.retired*` without logging, so they
must not run between `snapshot before` and `compare-undo`: compare-log would report their changes as unexplained,
and a locked X's lock reason as `log: old value does not match`. Either do not lock on the trial copy at all
(simplest; the trial then checks the log and undo without the lock), or, to rehearse production exactly, lock
**before** `snapshot before` and unlock only **after** `compare-undo`. After the undo, a locked X is back to its lock
reason (see "Undo after an unlock" above), so the unlock afterwards covers it.

Before `snapshot before`, run `snapshot estimate`: read-only, it counts per table the rows the before snapshot would
copy and prints a rough size (from `information_schema` sizes per row, data and indexes), per snapshot and for all
three. Table names and numbers only; it writes nothing. Use it to know the time and disk the copy needs.

What each step does and proves:

- **snapshot before**: copies, for every column with a foreign key to `users` or `provider`, the rows that hold X or
  P of any CSV row (manual rows too) or an account the run creates or reuses (if it exists already), and the
  accounts' own rows: `users`, `provider`, `person`, `person_name`, `person_attribute` of those people, and their
  `user_property` / `user_role`. Each table goes into `fixcheck_before_<table>` (`CREATE TABLE ... LIKE`: all
  columns, same primary key) with one `INSERT ... SELECT`; the catalog `fixcheck_tables` lists the snapshots.
  Big tables such as `obs` contribute only the rows of these accounts, but on production that can still be many
  rows (everything the affected staff created). Disk: `LIKE` copies the indexes too, so allow roughly three times
  (before, after, undone) the size of those rows with their indexes.
- **snapshot after**: the same row set again (the new accounts now exist), plus every key of the before snapshot
  and every key the run's log rows name, so inserted and deleted rows are both seen.
- **compare-log**: after = before + exactly the log, both ways. Every column whose value differs between before
  and after must end in the run's log rows with that value (a value changed twice has two rows, each old value
  being the previous new one); every inserted row has an insert row, every deleted row a delete row; and every log
  row must fit: its old value is the before value (or the previous log row's new value), an insert is of a row that
  did not exist, the last value logged is the after value. Values are compared as the log stores them (the column
  converted to utf8mb4 text, byte for byte); a column the fix keeps on purpose (`ON UPDATE` timestamps) simply shows
  no difference. Per table: rows compared, log rows, differences, explained, unexplained differences, unexplained
  log rows. Exit 1 if anything is unexplained.
- **snapshot undone**: the before keys plus every key the run's and the undo's log rows name.
- **compare-undo**: undone = before, every key and every column. The exception is an account the undo kept (still
  referenced, `KEPT` in the undo's output), found from the undo's own log rows (`<run id>-undo-<time>`): a `users`
  row the run inserted that the undo did not delete and did retire with its KEPT reason, and the rows of that
  account the run inserted and the undo did not delete (its person, names, attributes, provider, roles,
  properties). Any other inserted row still there is a difference. A kept row must equal the after snapshot,
  except the kept `users` row, which may differ only in `retired`, `retired_by`, `date_retired` and
  `retire_reason`. Kept rows are counted and listed in the details file; anything else that differs exits 1. Rows that
  reference a kept account (the reason it was kept, for example its new encounters) are outside the row set and
  are not compared at all. Exit 1 also when
  the undo has not been committed (no undo log rows).

The screen shows table names and counts only. Each problem (and each kept row) goes to
`trial-check-<compare-log|compare-undo>-<time>.csv` (mode 600, in the settings folder or `--out`): check, table,
primary key, column and what does not match (for example `value changed, not in the log`, `log: old value does not
match`, `row inserted, not in the log`); never a value. Exit codes: 0 everything explained / equal, 1 mismatches,
2 bad command line or refused database, 4 database error.

## Output files

All written to `--out` (default: the settings file's folder), mode 600, never overwritten (a name that exists
stops the run with exit 4: wait a second or use `--out`). `<time>` is `YYYYMMDD-HHMMSS`; with `--site` the site
is in the name (`fix-plan-cange-<time>.csv`).

| File | Holds | Share? |
| --- | --- | --- |
| `fix-problems-<time>.txt` | What stopped the run, as `<site> <username>: <reason>` (names, no passwords) | staff names: keep local |
| `fix-plan-<time>.csv` | Per account and table: columns `site, username, case, group, table, column, source, rows` (counts, no uuids) | staff names: keep local |
| `fix-changes-<time>.csv` | The same, for what an `--apply` committed | staff names: keep local |
| `fix-summary-<time>.csv` | Per row (a `retire` row has 0 moved and the log rows of its retire): records moved per kind (patients, visits, encounters, obs, ...), from the export and since the merge; encounter providers voided since the merge and encounters with several provider rows; encounter providers left on P after the window (`encounter_providers_after_window`, should be 0); clinical references left on the wrong provider (`clinical_left_*`, should be 0); `log_rows`, the change log rows of the row (the account's own changes are on the owner's row) | staff names: keep local |
| `fix-case2-<time>.csv` | Case 2 details (above) | staff names: keep local |
| `fix-plan-<time>.sql` | The exact SQL, **with password hashes and salts** | **do not share** |
| `fix-plan-<time>-entries.tsv` | The export entries the SQL loads (uuids and dates from patient exports) | **do not share** |
| `new-passwords-<time>.csv` | `username, temporary_password, status`, **plain-text passwords** | **do not share** |
| `fix-verify-<time>.csv` | `site, username, check, ok, detail` (counts and states) | staff names: keep local |
| `fix-error-<time>.txt` | A Python traceback after an unexpected error | keep local |
| `fix-log-<time>.csv` | After an `--apply`: the run's change log (above), secrets shown as `(secret)`; usernames, uuids and ids of the changed rows (encounters, obs, orders, patients) | **do not share** (patient record uuids, usernames) |
| `fix-undo-<time>.sql` | After an `--apply`: the undo script, **with password hashes and salts** | **do not share** |
| `trial-check-<kind>-<time>.csv` | `trial_check.py` only: table, key and column of each problem or kept row (no values) | keep local |

The new-passwords file is written (status `pending`) before the script runs, then replaced atomically with
`committed` or `not committed` per account. After a mysql failure or a Ctrl-C during the run the tool asks the
database which of the new accounts exist (a group's account and its password change commit together), so a
dropped connection after a commit still shows `committed`. `not confirmed` means the database could not be asked:
check by hand whether the account (the site user uuid) exists. `pending` is left only if the tool itself died
before the rewrite: check the database the same way. After a Ctrl-C over ssh the remote mysql may still be
finishing: check again before you rely on `not committed`. Passwords exist only for `--apply`. Deliver them to the
person by a private channel and delete the file afterwards.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Done (dry run, apply, verify with every check passed, lock, unlock) |
| 1 | Problems found, nothing changed (see the problems file), or clinical references left on the wrong provider after a dry run or apply (`WARNING` on screen; `clinical_left_*` or `encounter_providers_after_window` in the summary; every group still ran, and an apply committed them). The two look the same to a script: a problems file with no summary file means nothing changed, a summary file with the `WARNING` means the run finished. Also used when a `--verify` check failed, and for a lock problem (bad name, unknown acting user, users left unlocked) |
| 2 | Bad command line, or `--confirm-db` is not the connected database |
| 3 | The mysql command failed part way or the run was interrupted after the passwords file existed: groups that finished are committed (see the problems file and the passwords file's `status`) |
| 4 | Database or unexpected error, or an output file exists already (`fix-error-<time>.txt` has the details) |
| 130 | Interrupted before anything was written |

## Tests

```
python3 -m unittest discover -s tools/fix-user-mappings       # unit tests, no database
tools/fix-user-mappings/tests/run-integration.sh             # MySQL 5.6 in Docker (needs Docker; about 100 s)
```

The integration script starts the throwaway container `hai1309-test-mysql` (made-up people only) and removes it
when it ends. The migration tests use the same container, so do not run both at once: it tears that container down.

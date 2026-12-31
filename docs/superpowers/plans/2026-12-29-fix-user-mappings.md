# Fix wrongly mapped users (HAI-1349) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A tool, `tools/fix-user-mappings/fix_user_mappings.py`, that applies the reviewed HAI-1349 decisions to ZL Central (case 1, case 2 by login swap, reuse, one person in two sites), with a dry run, `--apply` and `--verify`.

**Architecture:** Pure Python modules build everything from the reviewed CSVs and the site exports (decisions, the exact list of site columns to move, the SQL); one `mysql` session per run executes a generated script, one transaction per account group, and prints tagged lines the tool parses back. The dry run is the same script ending each transaction with `ROLLBACK`, so its counts are exact.

**Tech Stack:** Python 3.9+ standard library only (`zoneinfo`, `argparse`, `configparser`, `csv`, `json`, `hashlib`, `secrets`, `subprocess`, `shlex`, `unittest`); MySQL 5.6 through a user-given `mysql` command; the MySQL 5.6 test container from `migration/tests/testdb.sh`.

**Spec:** `docs/superpowers/specs/2026-12-28-fix-user-mappings-design.md`

## Global Constraints

- Python 3.9+ (for `zoneinfo`), standard library only. Run tests with `python3 -m unittest discover -s tools/fix-user-mappings`.
- MySQL 5.6 SQL only: no JSON functions, window functions or CTEs.
- Never print or log a password, hash, salt, secret answer, TOTP secret, staff name or username. The screen gets counts only. Files with any of these are written mode 600 (`os.open(..., 0o600)`).
- Export files hold patient data: read them only to collect uuids, dates and audit/provider values; never print their content.
- The repo is public: tests and docs use made-up people only (Rosaline Jeanty / `rjeanty`, Wilner Dorvil / `wdorvil`, phone `37123456`).
- Merge times (UTC): Cange `2026-10-22T21:47Z`, HSN `2026-12-10T02:18Z`, SSPE `2026-12-21T23:54Z`. Server time zone: setting `server_timezone`, IANA zone, default `America/Port-au-Prince` (Haiti observes DST); all server-local conversions via `zoneinfo`, never a fixed offset.
- Audit-date match tolerance: 1 second (the importer's `AUDIT_DATE_TOLERANCE_MS = 1000`).
- Input CSV columns read (all others ignored): `case`, `new_username`, `reuse_account_uuid`, `same_person_as`, `username`, `central_user_uuid`, `central_provider_uuid`, `site_user_uuid`, `site_person_uuid`, `site_provider_uuid`. Files may be saved by Excel as CSV UTF-8 (BOM, CRLF).
- New and changed accounts record `--acting-user` (default `admin`) as `creator` / `changed_by` / `retired_by`, with `NOW()`.

## Review Focus

- A CSV saved by Excel: BOM, CRLF, blank trailing rows, `case` typed as `1.0` or ` 2 `, header with stray spaces: parsed as intended, never a silent skip. (Task 1)
- Export dates in every shape the exporter writes: `2026-03-01T10:00:00.000-0500`, `...+0000`, date-only `2026-03-01` (midnight stripped by the exporter), missing `dateChanged`: compared correctly in server-local time. (Task 3)
- The `mysql` session dies or a statement fails part of the way: committed groups stay, the failing group is rolled back, the tool exits non-zero naming how many groups committed, and a rerun finishes the rest without redoing anything. (Task 8)
- Usernames that differ only by case (`RJeanty-hsn` vs `rjeanty-hsn`): MySQL compares case-insensitively, so the "free username" check must too. (Task 5)
- The target changed since the review: Central account deleted, its provider now on another person, a site uuid now present: checks fail with the row named by site and username in the counts file, no change made. (Task 5)

---

## File Structure

All under `tools/fix-user-mappings/`:

| File | Responsibility |
|---|---|
| `fix_user_mappings.py` | CLI: settings, modes, orchestration, output files, screen counts |
| `inputs.py` | Settings file and reviewed CSVs: parse, normalise, offline checks, account groups |
| `passwords.py` | Random password, salt, OpenMRS hash, `system_id` with Luhn check digit |
| `exports.py` | Walk a site's export files into the list of (record, column, site value, date) entries |
| `db.py` | Run a script through the `mysql` command, parse tagged output; schema discovery |
| `checks.py` | Database-backed pre-checks |
| `actions.py` | SQL builders: load entries, create account, export-driven moves, since-merge moves, swap, retire/wipe |
| `verify.py` | Verify queries and their evaluation |
| `README.md` | What it does, settings, running on a copy then production, outputs, verify, after-steps |
| `test_inputs.py`, `test_passwords.py`, `test_exports.py`, `test_actions.py` | Unit tests |
| `test_integration.py` | Integration tests on the MySQL 5.6 container (skipped unless `FIX_TEST_MYSQL` is set) |
| `tests/schema.sql` | Minimal OpenMRS schema with the real foreign keys to `users` and `provider` |
| `tests/fake_site.py` | Builds a made-up site export directory and seed SQL for the integration tests |
| `tests/run-integration.sh` | `testdb.sh up`, create `fixum_db`, run `test_integration.py`, `testdb.sh down` |

---

### Task 1: Settings and reviewed CSVs (`inputs.py`)

**Files:**
- Create: `tools/fix-user-mappings/inputs.py`, `tools/fix-user-mappings/test_inputs.py`

**Interfaces:**
- Produces:
  - `@dataclass Site: name: str, csv: Path, exports: List[Path], merge_time: datetime (UTC, aware), facility: str, retired_log: Optional[Path]`
  - `@dataclass Settings: sites: Dict[str, Site] (ordered by merge_time), server_timezone: ZoneInfo, acting_user: str`
  - `load_settings(path: Path) -> Settings`: INI; `[general]` keys `server_timezone` (default `America/Port-au-Prince`), `acting_user` (default `admin`); one section per site with `csv`, `exports` (comma-separated), `merge_time`, `facility`, optional `retired_log`. Relative paths resolve against the settings file's directory.
  - `@dataclass Row: site: str, username: str, case: str ('1'|'2'|'manual'), new_username: str, reuse_account_uuid: str, same_person_as: str, central_user_uuid, central_provider_uuid, site_user_uuid, site_person_uuid, site_provider_uuid: str`
  - `load_rows(site: Site) -> List[Row]`
  - `offline_problems(rows: List[Row], settings: Settings) -> List[str]`: problems needing no database, each `"<site> <username>: <reason>"`
  - `@dataclass Group: central_user_uuid: str, rows: List[Row] (merge order), owner: Row` — rows sharing a ZL Central account and linked by `same_person_as`; `owner` is the earliest-merge row (its account is the one created/reused)
  - `build_groups(rows: List[Row], settings: Settings) -> List[Group]`: rows of the same Central account NOT linked by `same_person_as` become separate groups, applied one after another in merge order
  - `select_site(groups: List[Group], site: Optional[str]) -> List[Tuple[Group, List[Row]]]`: the groups with a row of `site` and, per group, only that site's rows (all rows when `site` is None). Offline checks always run on every site's rows.

- [ ] **Step 1: Write the failing tests** in `test_inputs.py` (temp files, made-up rows):
  - `test_settings_sites_ordered_by_merge_time`: three sections written out of order → `list(s.sites) == ['cange', 'hsn', 'sspe']`; `s.sites['hsn'].merge_time == datetime(2026,12,10,2,18,tzinfo=timezone.utc)`; relative `csv` resolved against the settings dir.
  - `test_excel_csv`: file written with `utf-8-sig`, CRLF, a blank trailing row, header `' case '`, case values `'1.0'`, `' 2 '`, `'Manual'` → cases `'1'`, `'2'`, `'manual'`; 3 rows.
  - `test_missing_column_is_an_error`: no `site_person_uuid` column → `SystemExit`.
  - `test_offline_problems`: each yields exactly one problem string containing the reason: empty `case` (`case is empty`), `case` `3` (`case must be 1, 2 or manual`), a non-uuid id (`not a uuid`), `reuse_account_uuid` on case 2 (`reuse only for case 1`), `same_person_as` naming a site with no row for the same Central account (`same_person_as`), the same Central account with case 1 in one file and 2 in another (`same case`), empty `new_username` on case 1 without reuse (`new_username`).
  - `test_build_groups_same_person`: Cange and HSN rows for Central `t1`, HSN `same_person_as='cange'` → one group, `owner.site == 'cange'`, rows in merge order.
  - `test_build_groups_different_people`: same Central account, no `same_person_as` → two groups, Cange first.
  - `test_manual_rows_not_grouped`: `manual` rows are excluded from groups.
  - `test_select_site`: Cange+HSN same-person group and an SSPE-only group; `select_site(groups, 'hsn')` → one group with only the HSN row; `None` → all groups, all rows.
- [ ] **Step 2: Run** `python3 -m unittest test_inputs` in `tools/fix-user-mappings`. Expected: FAIL (module not found).
- [ ] **Step 3: Implement `inputs.py`** with the interfaces above. Uuid check: `re.fullmatch(r'[0-9a-fA-F-]{36}', v)`; ids lower-cased. Normalise `case`: strip, lower, `'1.0'→'1'`, `'2.0'→'2'`.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit** `git add tools/fix-user-mappings/inputs.py tools/fix-user-mappings/test_inputs.py && git commit -m "HAI-1349: fix-user-mappings inputs"`

### Task 2: Passwords and system ids (`passwords.py`)

**Files:**
- Create: `tools/fix-user-mappings/passwords.py`, `tools/fix-user-mappings/test_passwords.py`

**Interfaces:**
- Produces:
  - `random_password() -> str`: 16 characters from `secrets`, at least one upper, lower, digit (meets OpenMRS's default password rules)
  - `new_salt() -> str`: `hashlib.sha512(secrets.token_bytes(64)).hexdigest()`
  - `openmrs_hash(password: str, salt: str) -> str`: `hashlib.sha512((password + salt).encode('utf-8')).hexdigest()` — confirm against openmrs-core `Security.encodeString`; if core differs, follow core and change the test vector
  - `luhn_system_id(n: int) -> str`: `f"{n}-{check}"` with the Luhn mod-10 check digit of `str(n)` (as openmrs-core `LuhnIdentifierValidator`)

- [ ] **Step 1: Write the failing tests:**
  - `test_hash_known_vector`: `openmrs_hash('Test1234', 'abc') == hashlib.sha512(b'Test1234abc').hexdigest()`; length 128, lowercase hex.
  - `test_random_password_rules`: 200 calls, each length 16, has upper, lower, digit; all distinct.
  - `test_luhn`: `luhn_system_id(1) == '1-8'`, `luhn_system_id(79927398713 // 10) == '7992739871-3'`.
- [ ] **Step 2: Run** `python3 -m unittest test_passwords`. Expected: FAIL.
- [ ] **Step 3: Implement** the four functions.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings passwords`).

### Task 3: Export entries (`exports.py`)

**Files:**
- Create: `tools/fix-user-mappings/exports.py`, `tools/fix-user-mappings/test_exports.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) Entry: table: str, key: Tuple[str, ...], column: str, site_value: str, date: Optional[str]` — `key` is `(uuid,)` for tables matched by uuid; `('person', person_uuid, date_created)` for `person_address`; `('encounter', encounter_uuid, provider_uuid, encounter_role_uuid)` for `encounter_provider`; `('person', person_uuid)` for `patient`. `date` is the server-local naive `'YYYY-MM-DD HH:MM:SS'` of the column's paired date (`dateCreated` for `creator`, `dateChanged` for `changed_by`; `None` for provider columns).
  - `to_server_local(iso: str, tz: ZoneInfo) -> str`
  - `collect_entries(export_dirs: List[Path], wanted_users: Set[str], wanted_providers: Set[str], tz: ZoneInfo) -> List[Entry]`: entries only where the site value is in `wanted_users` (for `creator`/`changed_by`) or `wanted_providers` (provider columns). Skips everything under `mapped_to_existing/`.
  - `site_user_file(export_dirs: List[Path], site_user_uuid: str) -> Optional[Path]` (finds `mapped_to_existing/<uuid>_user.json` anywhere under the dirs)
  - `EXPORT_LAYOUT`: the table below, as data

The layout (JSON path in the export file → table, key, columns). Paths ending `[]` are lists; `obs` recurse through `groupMembers`.

| File / path | Table | Key | User columns | Provider columns |
|---|---|---|---|---|
| `_patient.json` `patient` | `patient` | person uuid (`patient.person.uuid`) | creator, changed_by | |
| `patient.identifiers[]` | `patient_identifier` | uuid | creator, changed_by | |
| `patient.person`, `_person.json` root, `_user.json`/`_provider.json` `person` | `person` | uuid | creator, changed_by | |
| `…person.names[]` | `person_name` | uuid | creator, changed_by | |
| `…person.addresses[]` | `person_address` | person uuid + dateCreated | creator, changed_by | |
| `…person.attributes[]` | `person_attribute` | uuid | creator, changed_by | |
| `visits[]` / `visits[].attributes[]` | `visit` / `visit_attribute` | uuid | creator, changed_by | |
| `encounters[]` | `encounter` | uuid | creator, changed_by | |
| `encounters[].encounterProviders[]` | `encounter_provider` | encounter uuid + provider + role | creator, changed_by | provider_id |
| `encounters[].obs[]`, `obs[]` (+ `groupMembers`) | `obs` | uuid | creator | |
| `testOrders[]`, `drugOrders[]` | `orders` | uuid | creator | orderer |
| `medicationDispenses[]` | `medication_dispense` | uuid | creator, changed_by | dispenser |
| `programEnrollments[]` / `.states[]` | `patient_program` / `patient_state` | uuid | creator, changed_by | |
| `allergies[]` | `allergy` | uuid | creator, changed_by | |
| `voidedRecords` (HAI-1305 key, same shapes as encounters / drugOrders) | as above | as above | as above | as above |
| `_relationship.json` root | `relationship` | uuid | creator, changed_by | |
| `_user.json` root (not under `mapped_to_existing/`) | `users` | uuid | creator | |
| `_provider.json` root (not under `mapped_to_existing/`) | `provider` | uuid | creator, changed_by | |

Use `voidedDispenseOrders.VOIDED_RECORDS_KEY` from `src/services/` for the exact key name and shape.

- [ ] **Step 1: Write the failing tests** using a temp dir built by a helper in the test file (made-up uuids `site-user-1`, `site-prov-1` padded to uuid shape):
  - `test_to_server_local`: `('2026-03-01T15:00:00.000+0000', -5) → '2026-03-01 10:00:00'`; `('2026-03-01T10:00:00.000-0500', -5) → '2026-03-01 10:00:00'`; `('2026-03-01', -5) → '2026-03-01 00:00:00'`.
  - `test_encounter_and_obs`: one patient file, an encounter by the site user with a nested obs group (2 members, one by another user) → entries `('encounter',(enc,),'creator',site-user-1,'2026-03-01 10:00:00')`, obs group + 1 member, not the other user's member.
  - `test_encounter_provider_and_orders`: `encounter_provider` entry with key `('encounter', enc, site-prov-1, role)` column `provider_id`; drug order `orderer`; dispense `dispenser`; date `None`.
  - `test_address_keyed_by_person_and_date`.
  - `test_changed_by_only_when_site_user`: `changedBy` another user, `creator` site user → only the creator entry.
  - `test_mapped_to_existing_skipped`: a file under `mapped_to_existing/` contributes nothing; `site_user_file` finds it.
  - `test_metadata_uuid_never_an_entry`: an encounter's `location.uuid` / `encounterType.uuid` never appear as an entry key.
  - `test_imported_user_and_provider_files`: `_user.json` (not mapped) created by the site user → `users` and `person` entries.
- [ ] **Step 2: Run** `python3 -m unittest test_exports`. Expected: FAIL.
- [ ] **Step 3: Implement** `exports.py`: a recursive walker driven by `EXPORT_LAYOUT`; read each file once with `json.load`; ignore unknown keys.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings export entries`).

### Task 4: MySQL runner, schema discovery, integration harness (`db.py`)

**Files:**
- Create: `tools/fix-user-mappings/db.py`, `tools/fix-user-mappings/tests/schema.sql`, `tools/fix-user-mappings/tests/fake_site.py`, `tools/fix-user-mappings/tests/run-integration.sh`, `tools/fix-user-mappings/test_integration.py`

**Interfaces:**
- Produces:
  - `class Mysql: __init__(self, command: str)`; `run(self, script: str) -> List[List[str]]`: `subprocess.run(shlex.split(command) + ['-N', '-B', '--default-character-set=utf8'], input=script, text=True, capture_output=True)`; returns the rows (tab-split, `NULL`→`None`); on non-zero exit raises `MysqlError(stderr_last_line, rows_so_far)` (stderr never contains data values: only the error line).
  - `tagged(rows, tag: str) -> List[List[str]]`: rows whose first field is `tag`, without it.
  - `@dataclass Schema: user_columns: List[Tuple[str, str]], provider_columns: List[Tuple[str, str]], date_pairs: Dict[Tuple[str,str], str], has_date_created: Set[str], database: str`
  - `discover_schema(db: Mysql) -> Schema`: from `information_schema.KEY_COLUMN_USAGE` where `TABLE_SCHEMA = DATABASE()` and `REFERENCED_TABLE_NAME` in (`users`, `provider`); `date_pairs` maps `creator→date_created`, `changed_by→date_changed`, `voided_by→date_voided`, `retired_by→date_retired` where both columns exist.
- `tests/schema.sql`: tables `users, person, person_name, person_address, person_attribute, person_attribute_type, patient, patient_identifier, patient_identifier_type, provider, providermanagement_provider_role, role, user_role, user_property, location, visit, visit_attribute, encounter, encounter_role, encounter_provider, obs, orders, medication_dispense, patient_program, patient_state, allergy, relationship, concept, global_property`, with the OpenMRS column names used by this plan (users: `user_id, system_id, username, password, salt, secret_question, secret_answer, creator, date_created, changed_by, date_changed, person_id, retired, retired_by, date_retired, retire_reason, uuid`) and real FOREIGN KEYs to `users(user_id)` / `provider(provider_id)`. `concept.creator` is a metadata user FK that must never move.
- `tests/fake_site.py`: `build(tmp: Path) -> FakeSite` writing a made-up export (patient files, `mapped_to_existing/<site user>_user.json`, a settings file, a reviewed CSV) and `seed_sql: str` for the target (Central `rjeanty` = Rosaline Jeanty with provider, admin, roles, the imported records already attributed to Central `rjeanty` with the export's dates, a concept created by Central `rjeanty`, a later `changed_by` on one site encounter, a `voided_by` on one site obs, an encounter provider added later).
- `test_integration.py`: `@unittest.skipUnless(os.environ.get('FIX_TEST_MYSQL'), ...)`; `setUp` drops/creates `fixum_db`, loads `tests/schema.sql` and `seed_sql`.
- `tests/run-integration.sh`: `../../migration/tests/testdb.sh up`, create `fixum_db`, `FIX_TEST_MYSQL="docker exec -i hai1309-test-mysql env MYSQL_PWD=pw-9f3k mysql -uroot fixum_db" python3 -m unittest test_integration`, `testdb.sh down` (trap).

- [ ] **Step 1: Write the failing test** `test_discover_schema`: after seeding, `('encounter','creator') in s.user_columns`, `('encounter_provider','provider_id') in s.provider_columns`, `s.date_pairs[('obs','voided_by')] == 'date_voided'`, `s.database == 'fixum_db'`; and `test_mysql_error`: `Mysql(cmd).run('select * from no_such_table;')` raises `MysqlError`.
- [ ] **Step 2: Run** `tools/fix-user-mappings/tests/run-integration.sh`. Expected: FAIL.
- [ ] **Step 3: Implement** `db.py`, `tests/schema.sql`, `tests/fake_site.py`, `tests/run-integration.sh`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings mysql runner and test harness`).

### Task 5: Database pre-checks (`checks.py`)

**Files:**
- Create: `tools/fix-user-mappings/checks.py`
- Test: `tools/fix-user-mappings/test_integration.py`

**Interfaces:**
- Consumes: `Row`, `Group`, `Settings` (Task 1); `Mysql` (Task 4); `site_user_file` (Task 3).
- Produces: `db_problems(groups: List[Group], settings: Settings, db: Mysql) -> List[str]` (same `"<site> <username>: <reason>"` form), and `@dataclass TargetState` per group (`central_user_id, central_person_id, central_provider_id, retired_before_merge: bool, logged_in_since_merge: bool, existing_new_account_id: Optional[int], swap_done: bool`) returned by `load_state(groups, settings, db) -> Tuple[Dict[str, TargetState], int]` keyed by the owner row's `site_user_uuid` (lowercase; ruling: groups can share a Central account), TargetState also carries `x_username`, `reuse_user_id`, `reuse_provider_id`, plus the current `MAX(user_id)` (new accounts get `luhn_system_id(max + 1)`, `max + 2`, … in plan order). `retired_before_merge` comes from the site's `retired_log` (column `target_uuid`); `logged_in_since_merge` from `user_property lastLoginTimestamp` (epoch ms) after the owner row's merge time.

Checks (each a problem string when it fails): Central user exists; Central provider exists and its `person_id` equals the Central user's; site user export file exists and its `person.uuid` equals `site_person_uuid`; site user/person/provider uuid not on the target unless it is this row's own account from an earlier run (`swap_done` / `existing_new_account_id`); `new_username` free, compared with `LOWER()`, unless it belongs to this row's own accounts; `reuse_account_uuid` exists; case 2 only if `logged_in_since_merge`; the acting user exists; with `--site`, a later row of a `same_person_as` group whose owner's account does not exist yet: `run <owner site> first`.

- [ ] **Step 1: Write the failing integration tests:** `test_checks_pass_on_fake_site` (no problems); `test_later_site_first_fails` (`--site hsn` on a same-person group before Cange → `run cange first`); `test_username_taken_case_insensitive` (`RJeanty-hsn` taken by `rjeanty-hsn`); `test_central_provider_other_person`; `test_site_person_already_on_target`; `test_case2_without_login`; `test_reuse_missing`.
- [ ] **Step 2: Run** `tests/run-integration.sh`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** `checks.py` with one batched query per check kind (`WHERE uuid IN (...)`), not one per row.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings pre-checks`).

### Task 6: Case 1 SQL (`actions.py`)

**Files:**
- Create: `tools/fix-user-mappings/actions.py`, `tools/fix-user-mappings/test_actions.py`
- Test: `tools/fix-user-mappings/test_integration.py`

**Interfaces:**
- Consumes: `Entry` (Task 3), `Schema` (Task 4), `TargetState` (Task 5), `passwords` (Task 2).
- Produces (each returns SQL text; statements that change rows are followed by `SELECT 'COUNT', '<group>', '<table>', '<column>', '<source>', ROW_COUNT();` where `<source>` is `export` or `since-merge`):
  - `load_entries_sql(entries: List[Entry], group_key: str) -> str`: `CREATE TEMPORARY TABLE IF NOT EXISTS fix_entry (grp VARCHAR(40), tbl VARCHAR(64), k1 CHAR(38), k2 CHAR(38), k3 VARCHAR(38), col VARCHAR(64), site_value CHAR(38), dt DATETIME, KEY(grp, tbl, col))` + batched INSERTs of 500 rows
  - `create_account_sql(row: Row, site: Site, export_user: dict, acting_user: str, username: str, password: str, salt: str, system_id: str, lock_reason: Optional[str] = None) -> str` — when `lock_reason` is given (users are locked, Task 12), the new account is created retired with that reason, so unlocking enables it with everyone else: person (site person uuid, gender), names and phone attributes (export uuids, attribute types that exist on the target), users (site user uuid, the given `system_id`; `password = openmrs_hash(password, salt)`), `user_role` for export role uuids that exist, `user_property` `forcePassword=true`, `allowedVisitLocations=<site facility>`, `defaultLocale` from export, provider (site provider uuid, site provider role if it exists, identifier only if free). Sets `@new_user`, `@new_provider`.
  - `reuse_account_sql(row, reuse_uuid, site, acting_user) -> str`: sets `@new_user`; `@new_provider` to its provider, creating one with the site provider uuid if none.
  - `export_moves_sql(group_key: str, schema: Schema, x_id: int, p_id: int) -> str`: per (table, column) present in `fix_entry` for the group, an `UPDATE … JOIN fix_entry` that sets the column to `@new_user` / `@new_provider` where the column equals `x_id` / `p_id` and, for user columns, `ABS(TIMESTAMPDIFF(SECOND, t.<date col>, e.dt)) <= 1`. Joins: uuid tables on `t.uuid = e.k1`; `patient` via `person.uuid`; `person_address` via `person.uuid = e.k2` and date; `encounter_provider` via `encounter.uuid`, `provider.uuid`, `encounter_role.uuid`.
  - `retire_and_wipe_sql(x_id: int, acting_user: str, reason: str) -> str`: `retired=1`, `retired_by`, `date_retired=NOW()`, `retire_reason`, `password=NULL`, `salt=NULL`, `secret_question=NULL`, `secret_answer=NULL`; delete `user_property` `authentication.secondaryType`, `authentication.totp.secret`. Reason text: `'HAI-1349: reactivated by the merge for another person; retired again'`.

- [ ] **Step 1: Write the failing tests.** Unit (`test_actions.py`): `test_export_moves_sql_only_touches_entry_tables` (generated SQL mentions only tables present in the entries, never `concept`); `test_load_entries_batches` (1201 entries → 3 INSERTs). Integration: `test_case1_apply` on the fake site, then assert: new user with the site uuid and username `rjeanty-hsn`, `forcePassword=true`, password matches `openmrs_hash(<returned password>, salt)`; every site encounter/obs/name created by the site user now has the new account; the encounter with a later `changed_by` keeps `changed_by` = Central; the `voided_by` obs keeps Central; the later encounter provider keeps the Central provider; `concept.creator` unchanged; encounter providers and orders from the export moved to the new provider; a site record created by a different site user mapped to the same Central account (other-site test row) unchanged. `test_case1_reactivated_retired_and_wiped` (retired, NULL password/salt/secret, 2FA properties gone, `allowedVisitLocations` kept). `test_reuse_with_and_without_provider`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `actions.py` case 1 functions.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings case 1`).

### Task 7: Case 2 SQL: since-merge moves and login swap

**Files:**
- Modify: `tools/fix-user-mappings/actions.py`
- Test: `tools/fix-user-mappings/test_actions.py`, `tools/fix-user-mappings/test_integration.py`

**Interfaces:**
- Produces:
  - `since_merge_moves_sql(group_key: str, schema: Schema, x_id: int, p_id: int, merge_local: str) -> str`: for each `(table, column)` in `schema.user_columns` with a date pair, excluding tables `users`, `user_property`, `user_role`, `provider`: `UPDATE t SET col=@new_user WHERE col=x_id AND <date col> > merge_local`; for each `schema.provider_columns` on a table in `schema.has_date_created`: `… WHERE col=p_id AND date_created > merge_local`. Columns without a date are not moved and reported with `SELECT 'NODATE', '<group>', '<table>', '<column>', COUNT(*) …`.
  - `swap_sql(x_id: int, original_username: str, central_username: str, acting_user: str, x_retired_before: bool, reset_password: Optional[Tuple[str, str]]) -> str`: copy `password, salt, secret_question, secret_answer` from X to `@new_user`; copy X's `user_property` `authentication.secondaryType`, `authentication.totp.secret`, `allowedVisitLocations`, `defaultLocale` (replacing the new account's); copy X's `user_role` rows; rename X to `central_username`; rename `@new_user` to `original_username`; wipe X's password/salt/secret/2FA properties; then either retire X (`x_retired_before`) or set `reset_password` (hash, salt) and `forcePassword=true` on X. Order: rename X first (unique usernames).
  - Case 2 accounts are created by `create_account_sql` with username `f"{original}-fixtmp"`.

- [ ] **Step 1: Write the failing tests.** Unit: `test_since_merge_skips_account_tables`; `test_since_merge_reports_columns_without_date`. Integration: `test_case2_apply`: after apply, the new account (site uuid) has username `rjeanty` and X's hash, salt, 2FA properties and allowed locations; X is `rjeanty-central`; site records moved per export; encounters created by X after the merge moved; X's pre-merge Central encounters unchanged; X retired with no password (fixture: retired before merge). `test_case2_central_active_gets_reset`: fixture variant with X not retired before → X has a new hash and `forcePassword=true`, and the password is returned for the passwords file.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings case 2 swap`).

### Task 8: Script assembly, transactions, reruns

**Files:**
- Modify: `tools/fix-user-mappings/actions.py`
- Test: `tools/fix-user-mappings/test_integration.py`

**Interfaces:**
- Produces:
  - `@dataclass GroupPlan: key: str, group: Group, passwords: List[Tuple[str, str]] (username, password; only for accounts this run creates or resets), sql: str`
  - `plan_group(group: Group, state: TargetState, settings: Settings, schema: Schema, entries_by_site: Dict[str, List[Entry]], next_user_id: Iterator[int]) -> GroupPlan`: uses existing state to skip what an earlier run did (account exists → no create and no password; X already renamed → no swap); each later row of a `same_person_as` group moves its own site's entries to the owner's account, found by the owner's site user uuid (or reuse uuid) when the owner's site ran earlier. Takes only the rows `select_site` picked.
  - `run_script(plans: List[GroupPlan], apply: bool) -> str`: `SET autocommit=0;` then per group `START TRANSACTION; <load entries> <sql> SELECT 'DONE', '<key>'; COMMIT;` (or `ROLLBACK;` when not `apply`); temporary table cleared per group (`DELETE FROM fix_entry WHERE grp=…` after use).
  - `parse_counts(rows) -> Dict[str, List[Tuple[table, column, source, int]]]` and the list of `DONE` keys.

- [ ] **Step 1: Write the failing integration tests:** `test_site_by_site_same_person` (apply `cange`, verify `cange`, then apply `hsn`: one account, both sites' entries on it, HSN rows untouched by the Cange run); `test_dry_run_changes_nothing` (row counts of every table identical before/after; counts reported > 0); `test_failure_part_way_then_rerun` (inject a failing statement into the second group's SQL: first group committed, second rolled back, `MysqlError` raised with one `DONE`; rerun without the fault completes the second and changes nothing in the first: zero counts, no new password); `test_same_person_two_sites` (one new account, both sites' entries on it).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings transactions and reruns`).

### Task 9: CLI and output files (`fix_user_mappings.py`)

**Files:**
- Create: `tools/fix-user-mappings/fix_user_mappings.py`
- Test: `tools/fix-user-mappings/test_integration.py`

**Interfaces:**
- Consumes: everything above.
- Produces: `main(argv=None) -> int`. Options: `--settings PATH` (required), `--mysql CMD` (required), `--site NAME` (optional, one of the settings' sites; default all, in merge order), `--apply`, `--confirm-db NAME` (required with `--apply`; must equal `SELECT DATABASE()`, else exit 2 before any change), `--verify` (Task 10), `--out DIR` (default: the settings file's directory). Flow: load settings and rows → offline problems → connect, `discover_schema`, `db_problems` → if any problem: write `fix-problems-<time>.txt` (mode 600), print the count, exit 1 → collect entries per site (only the rows' site users/providers) → plans → run → write outputs.
- Output files (mode 600, `<time>` = `%Y%m%d-%H%M%S`; with `--site`, the names are `fix-<kind>-<site>-<time>…`):
  - `fix-plan-<time>.csv`: `site, username, case, group, table, column, source, rows`
  - `fix-plan-<time>.sql`: the script with entry INSERTs replaced by `-- entries: see fix-plan-<time>-entries.tsv`, and that TSV
  - `fix-summary-<time>.csv`: one line per row: `site, username, case`, then per kind `patients, visits, encounters, encounter_providers, obs, orders, medication_dispenses, program_enrollments, other`, each as `<kind>_export` and (case 2) `<kind>_since_merge`. Kind counts = rows whose `creator` moved in that table, except `encounter_providers` = `provider_id` moves; `patients` = `patient` table.
  - `--apply` only: `fix-changes-<time>.csv` (same columns as the plan) and `new-passwords-<time>.csv` (`username, temporary_password`).
- Screen: problems count, or per site and case: groups, and totals per kind; `manual` rows count; file names; elapsed time per phase (reading exports, checks, running the script). No usernames.
- If any user has `retire_reason = 'Temp - HAI-1349 user fix'` (Task 12's lock), new accounts are created with that lock (pass `lock_reason`); the screen says users are locked.

- [ ] **Step 1: Write the failing integration tests:** `test_cli_dry_run_files` (files exist, mode `0o600`, summary row for the case 2 fake row has `encounters_since_merge > 0`; stdout contains no username or password from the fixtures); `test_cli_apply_requires_confirm_db` (`--apply` without/with wrong `--confirm-db` → exit 2, nothing changed); `test_cli_problems_stop_everything` (one bad row → exit 1, nothing changed, problems file names the row).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings CLI`).

### Task 10: Verify (`verify.py`, `--verify`)

**Files:**
- Create: `tools/fix-user-mappings/verify.py`
- Modify: `tools/fix-user-mappings/fix_user_mappings.py`
- Test: `tools/fix-user-mappings/test_integration.py`

**Interfaces:**
- Produces: `verify(groups, settings, schema, entries_by_site, db) -> List[Check]` with `@dataclass Check: site, username, name, ok: bool, detail: str` (detail = counts only). Read-only script (no transaction needed; `SELECT`s only).
- Checks per row (names fixed, used in the CSV): `account_exists` (site uuid, or reuse uuid), `provider_exists`, `usernames` (case 1: `new_username` on the new account; case 2: original on the new account, `new_username` on X), `force_password` (new case 1 account; X when reset), `export_entries_moved` (count of entries whose column now holds the new account/provider; `detail` reports moved / changed-after-merge / still-X), `nothing_left_on_x` (zero entries still holding X or P with the export's date), `since_merge_moved` (case 2: zero rows with X/P after the merge outside account tables), `retired_and_wiped` (where required: retired, NULL password/salt/secret, no 2FA properties).
- `--verify` (honours `--site`) writes `fix-verify-<time>.csv` (`site, username, check, ok, detail`), prints pass/fail counts, exits 1 on any failure.

- [ ] **Step 1: Write the failing integration tests:** `test_verify_passes_after_apply`; `test_verify_fails_on_broken_state` (after apply, set one moved obs's `creator` back to X → `nothing_left_on_x` fails, exit 1); `test_verify_before_apply_fails` (every row fails `account_exists`).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings verify`).

### Task 12: Lock and unlock users during the fix (`lock.py`)

**Files:**
- Create: `tools/fix-user-mappings/lock.py`
- Modify: `tools/fix-user-mappings/fix_user_mappings.py`
- Test: `tools/fix-user-mappings/test_integration.py`

**Interfaces:**
- Produces: `LOCK_REASON = 'Temp - HAI-1349 user fix'`; `lock_users(db: Mysql, acting_user: str, keep: List[str]) -> Tuple[int, int]` (retired now, left active outside `keep`); `unlock_users(db: Mysql) -> int` (un-retired). Same model as `migration/lib.sh` `lock_users` (step 05) and step 20's un-retire: retire every active user except the acting user, `ccIntegrationUser` and `--keep` names (`retired=1, retire_reason=LOCK_REASON, retired_by=<acting user id>, date_retired=NOW()`); unlock un-retires only users with `retire_reason = LOCK_REASON` (and clears `retired_by`, `date_retired`, `retire_reason`). Users retired for any other reason (including the fix's own `HAI-1349: … retired again`) stay retired.
- CLI: `--lock-users` and `--unlock-users` (each requires `--confirm-db`, exclusive with `--apply`/`--verify`; `--keep USER` repeatable). Prints counts only, and reminds to restart OpenMRS after locking (retiring does not end open sessions).

- [ ] **Step 1: Write the failing integration tests:** `test_lock_then_unlock` (all but acting user and `ccIntegrationUser` retired with `LOCK_REASON`; a user already retired for another reason keeps its reason; unlock restores exactly the locked ones); `test_fix_while_locked` (lock, apply case 1 and case 2: the fix's re-retired account keeps the fix's reason after unlock; new accounts are created locked and become active on unlock; the case 2 Central account reset during the lock is active after unlock); `test_lock_requires_confirm_db`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** (`HAI-1349: fix-user-mappings lock and unlock users`).

### Task 11: README and a real-data dry run

**Files:**
- Create: `tools/fix-user-mappings/README.md`
- Modify: `tools/check-user-mappings/README.md` (one line pointing to fix-user-mappings)

- [ ] **Step 1: Write `README.md`:** what it does (cases, swap, reuse, one person two sites, export-driven moves), the settings file with the three sites' merge times and facility uuids (HSN `97c241a0-eaec-11e5-a837-0800200c9a66`, SSPE `209c84cf-4cd7-4908-a946-030499c1ff75`, Cange `328f68e4-0370-102d-b0e3-001ec94a0cc1`), running, one site at a time (Cange, HSN, SSPE): `--site cange` dry run on a local copy → read plan and summary → `--apply --confirm-db` → `--verify --site cange` → rerun `check_user_mappings.py` for Cange → next site; then the same on production during downtime: backup → `--lock-users` → restart OpenMRS (drops sessions) → per site dry run, apply, verify → `--unlock-users` → restart and rebuild the search index; outputs and which hold passwords; after-steps (restart OpenMRS, rebuild search index, full PETL refresh, tell each person their username and temporary password); tests (unit command, `tests/run-integration.sh`).
- [ ] **Step 2: Run all unit tests and the integration suite.** `python3 -m unittest discover -s tools/fix-user-mappings` and `tools/fix-user-mappings/tests/run-integration.sh`. Expected: all PASS.
- [ ] **Step 3: Dry run on the local ZL Central copy** (human-run or with the user's go-ahead; it reads patient exports and staff data): the user's copy in `mysql56`, settings pointing at `~/exports/migrations/cleanup`. Expected: problems file or plan + summary; report counts only.
- [ ] **Step 4: Commit** (`HAI-1349: fix-user-mappings README`).

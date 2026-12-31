"""A made-up site for the integration tests: export files, settings, reviewed CSV and the target seed SQL.

Story: at the site, user `rjeanty` (Rosa Jeantyfake, a made-up person; the username matches Central's Rosaline
Jeanty by chance, the person differs) did the work. In the merge she was wrongly mapped to Central `rjeanty`, so on the target her records say creator = rjeanty. The seed holds that state,
plus things that must NOT move (a concept made by the real Central rjeanty, post-merge changes).
Server local time is UTC-5 in March, so export 15:00Z is 10:00 local.
"""
import json
import uuid as _uuid
from dataclasses import dataclass
from pathlib import Path

EXPORT_T = '2026-03-01T15:00:00.000+0000'   # 10:00 local
EXPORT_T2 = '2026-03-02T15:00:00.000+0000'  # 10:00 local, next day
EXPORT_JULY = '2026-07-15T15:00:00.000+0000'  # summer (DST, UTC-4): 11:00 local
LOCAL_T = '2026-03-01 10:00:00'
LOCAL_T2 = '2026-03-02 10:00:00'
LOCAL_JULY = '2026-07-15 11:00:00'
LATER = '2026-11-05 09:00:00'               # after the merge (merge_time below is 2026-10-22)


LOGIN_MS = 1793872800000  # 2026-11-05T09:00Z-ish: after the Cange merge (2026-10-22), before HSN (2026-12-10)


def uid(name: str) -> str:
    """A made-up uuid-shaped id from a short name."""
    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, 'fix-user-mappings-test/' + name))


@dataclass
class FakeSite:
    settings_path: Path
    csv_path: Path
    export_dir: Path
    seed_sql: str
    # ids on the target (users.user_id etc.)
    admin_id = 1
    integration_id = 2
    central_user_id = 3       # Central rjeanty
    wilner_id = 4             # Wilner Dorvil (imported as himself)
    central_provider_id = 1
    # uuids
    central_user_uuid = uid('central-rjeanty')
    central_provider_uuid = uid('central-rjeanty-prov')
    central_person_uuid = uid('central-rjeanty-person')
    site_user_uuid = uid('site-rosaline')
    site_person_uuid = uid('site-rosaline-person')
    site_provider_uuid = uid('site-rosaline-prov')
    wilner_uuid = uid('site-wilner')
    patient_uuid = uid('patient-person')
    visit_uuid = uid('visit-1')
    visit2_uuid = uid('visit-2')   # July (DST) visit
    dispense_uuid = uid('dispense-1')
    enc1_uuid = uid('enc-1')
    enc2_uuid = uid('enc-2')
    obs1_uuid = uid('obs-1')
    obs2_uuid = uid('obs-2')      # by Wilner
    obs3_uuid = uid('obs-3')      # voided by Central after the merge
    order_uuid = uid('order-1')
    role_uuid = uid('enc-role')
    concept_uuid = uid('concept-1')
    late_ep_uuid = uid('enc-prov-late')
    other_ep_uuid = uid('enc-prov-other')     # on enc-1, another provider, entered by the site user
    other_provider_uuid = uid('other-prov')
    other_site_enc_uuid = uid('enc-other-site')
    address_uuid = uid('address-1')            # the site's address (no uuid in the export)
    late_address_uuid = uid('address-late')    # added on Central after the merge, same person  # made by another site's user mapped to Central rjeanty
    site_name_uuid = uid('site-rosaline-name')
    site_phone_uuid = uid('site-rosaline-phone')
    phone_type_uuid = uid('phone-type')
    provider_role_uuid = uid('prov-role')
    provider_user_role_uuid = uid('role-2')   # role 'Provider'
    # second site (add_hsn): the same person, merged later
    hsn_user_uuid = uid('hsn-rosaline')
    hsn_person_uuid = uid('hsn-rosaline-person')
    hsn_provider_uuid = uid('hsn-rosaline-prov')
    # case 2 (case2_seed_sql)
    clerk_role_uuid = uid('role-3')
    central_enc_uuid = uid('enc-central')     # Central rjeanty's own, before the merge
    late_enc_uuid = uid('enc-late')           # created by X after the merge
    late_enc_ep_uuid = uid('enc-late-prov')
    late_obs_uuid = uid('obs-late')
    # a later site, SSPE (add_sspe): another person mapped onto Central rjeanty, no CSV row
    sspe_user_uuid = uid('sspe-other')
    sspe_provider_uuid = uid('sspe-other-prov')
    sspe_enc_uuid = uid('enc-sspe')
    sspe_ep_uuid = uid('enc-sspe-prov')
    # the HSN site's own record (add_hsn): an encounter the HSN user made, imported under X / P
    hsn_enc_uuid = uid('enc-hsn')
    hsn_ep_uuid = uid('enc-hsn-prov')
    late_location_uuid = uid('loc-late')      # case2_seed_sql: where enc-late happened
    # add_second_provider: a second provider of the site person, mapped onto P too (not in the CSV)
    second_provider_uuid = uid('site-rosaline-prov-2')
    second_enc_uuid = uid('enc-prov-2')
    second_ep_uuid = uid('enc-prov-2-ep')
    second_order_uuid = uid('order-prov-2')
    # add_other_person_provider: another person's provider at the same site, mapped onto P (not in the CSV)
    stranger_provider_uuid = uid('site-stranger-prov')


def _ref(u):
    return {'uuid': u}


def _audit(user, date=EXPORT_T, changed_by=None, changed=None):
    rec = {'creator': _ref(user), 'dateCreated': date}
    if changed_by:
        rec['changedBy'] = _ref(changed_by)
        rec['dateChanged'] = changed
    return rec


def _write(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def build(tmp: Path) -> FakeSite:
    S = FakeSite
    exp = tmp / 'export'
    # site user file (mapped to Central) and an imported, non-mapped user
    _write(exp / 'mapped_to_existing' / (S.site_user_uuid + '_user.json'),
           {'uuid': S.site_user_uuid, 'username': 'rjeanty', 'roles': [_ref(S.provider_user_role_uuid)],
            'userProperties': {'defaultLocale': 'fr', 'lastLoginTimestamp': '1'},
            'person': {'uuid': S.site_person_uuid, 'gender': 'F', 'names': [
                {'uuid': S.site_name_uuid, 'preferred': True, 'givenName': 'Rosa', 'familyName': 'Jeantyfake'}],
                'attributes': [{'uuid': S.site_phone_uuid, 'value': '37123456',
                                'attributeType': _ref(S.phone_type_uuid)}]},
            **_audit(S.wilner_uuid)})
    _write(exp / ('%s_user.json' % S.wilner_uuid),
           {'uuid': S.wilner_uuid, 'person': {'uuid': uid('wilner-person')}, **_audit(S.site_user_uuid)})
    _write(exp / 'mapped_to_existing' / (S.site_provider_uuid + '_provider.json'),
           {'uuid': S.site_provider_uuid, 'identifier': 'rjeanty', 'providerRole': _ref(S.provider_role_uuid),
            'person': {'uuid': S.site_person_uuid}, **_audit(S.site_user_uuid)})
    _write(exp / 'p1_patient.json', {
        'patient': {'uuid': S.patient_uuid, **_audit(S.site_user_uuid),
                    'person': {'uuid': S.patient_uuid, **_audit(S.site_user_uuid), 'names': [
                        {'uuid': uid('name-1'), **_audit(S.site_user_uuid)}],
                        'addresses': [{'cityVillage': 'Lascahobas', **_audit(S.site_user_uuid)}]}},
        'visits': [{'uuid': S.visit_uuid, **_audit(S.site_user_uuid)},
                   {'uuid': S.visit2_uuid, **_audit(S.site_user_uuid, EXPORT_JULY)}],
        'encounters': [
            {'uuid': S.enc1_uuid, **_audit(S.site_user_uuid),
             'encounterProviders': [{'provider': _ref(S.site_provider_uuid), 'encounterRole': _ref(S.role_uuid),
                                     **_audit(S.site_user_uuid)},
                                    {'provider': _ref(S.other_provider_uuid), 'encounterRole': _ref(S.role_uuid),
                                     **_audit(S.site_user_uuid)}],
             'obs': [{'uuid': S.obs1_uuid, **_audit(S.site_user_uuid), 'groupMembers': []},
                     {'uuid': S.obs2_uuid, **_audit(S.wilner_uuid), 'groupMembers': []},
                     {'uuid': S.obs3_uuid, **_audit(S.site_user_uuid), 'groupMembers': []}]},
            {'uuid': S.enc2_uuid, **_audit(S.site_user_uuid, EXPORT_T, S.site_user_uuid, EXPORT_T2),
             'encounterProviders': [], 'obs': []}],
        'drugOrders': [{'uuid': S.order_uuid, 'orderer': _ref(S.site_provider_uuid), **_audit(S.site_user_uuid)}],
        'medicationDispenses': [{'uuid': S.dispense_uuid, 'dispenser': _ref(S.site_provider_uuid),
                                 **_audit(S.site_user_uuid)}]})

    (tmp / 'cange.csv').write_text(
        'username,case,new_username,reuse_account_uuid,same_person_as,central_user_uuid,central_provider_uuid,'
        'site_user_uuid,site_person_uuid,site_provider_uuid\n'
        'rjeanty,2,,,,%s,%s,%s,%s,%s\n' % (S.central_user_uuid, S.central_provider_uuid, S.site_user_uuid,
                                           S.site_person_uuid, S.site_provider_uuid))
    (tmp / 'cange_provider_mappings.csv').write_text('%s rjeanty,%s\n' % (S.site_provider_uuid,
                                                                         S.central_provider_uuid))
    (tmp / 'settings.ini').write_text(
        '[general]\nserver_timezone = America/New_York\nacting_user = admin\nmerges = cange\n\n'
        '[cange]\nretired_log = none\ncsv = cange.csv\nexports = export\nmerge_time = 2026-10-22T21:47Z\nfacility = Test Clinic\n'
        'provider_mappings = cange_provider_mappings.csv\n')

    seed = """
set foreign_key_checks = 0;
insert into person (person_id, gender, creator, date_created, uuid) values
  (1, 'M', 1, '2020-01-01 00:00:00', '%(p_admin)s'),
  (2, 'M', 1, '2020-01-01 00:00:00', '%(p_int)s'),
  (3, 'F', 1, '2020-01-01 00:00:00', '%(p_central)s'),
  (4, 'M', 1, '%(t)s', '%(p_wilner)s'),
  (5, 'F', 3, '%(t)s', '%(patient)s');
insert into person_name (person_id, given_name, family_name, preferred, creator, date_created, uuid) values
  (3, 'Rosaline', 'Jeanty', 1, 1, '2020-01-01 00:00:00', '%(n_central)s'),
  (5, 'Test', 'Patient', 1, 3, '%(t)s', '%(n_patient)s');
insert into users (user_id, system_id, username, password, salt, creator, date_created, person_id, uuid) values
  (1, 'admin', 'admin', 'x', 'x', 1, '2020-01-01 00:00:00', 1, '%(u_admin)s'),
  (2, 'ccIntegrationUser', 'ccIntegrationUser', 'x', 'x', 1, '2020-01-01 00:00:00', 2, '%(u_int)s'),
  (3, 'rjeanty', 'rjeanty', 'x', 'x', 1, '2020-01-01 00:00:00', 3, '%(central_user)s'),
  (4, 'wdorvil', 'wdorvil', 'x', 'x', 3, '%(t)s', 4, '%(wilner)s');
insert into user_property (user_id, property, property_value) values (3, 'defaultLocale', 'fr'),
  (3, 'lastLoginTimestamp', '%(login_ms)s');
insert into role (role, description, uuid) values
  ('System Developer', 'all', '%(r1)s'), ('Provider', 'clinician', '%(r2)s');
insert into user_role (user_id, role) values (1, 'System Developer'), (2, 'System Developer'),
  (3, 'Provider'), (4, 'Provider');
insert into providermanagement_provider_role (provider_role_id, name, creator, date_created, uuid)
  values (1, 'Clinician', 1, '2020-01-01 00:00:00', '%(pr)s');
insert into provider (provider_id, person_id, identifier, provider_role_id, creator, date_created, uuid)
  values (1, 3, 'rjeanty', 1, 1, '2020-01-01 00:00:00', '%(central_prov)s'),
         (2, 1, 'other', 1, 1, '2020-01-01 00:00:00', '%(other_prov)s');
insert into person_attribute_type (person_attribute_type_id, name, creator, date_created, uuid)
  values (1, 'Telephone Number', 1, '2020-01-01 00:00:00', '%(phone_type)s');
insert into encounter_role (encounter_role_id, name, creator, date_created, uuid)
  values (1, 'Clinician', 1, '2020-01-01 00:00:00', '%(role)s');
insert into concept (concept_id, short_name, creator, date_created, uuid)
  values (1, 'Made by Central', 3, '2020-06-01 00:00:00', '%(concept)s');
insert into patient (patient_id, creator, date_created) values (5, 3, '%(t)s');
insert into person_address (person_id, city_village, creator, date_created, uuid) values
  (5, 'Lascahobas', 3, '%(t)s', '%(address)s'), (5, 'Mirebalais', 3, '%(later)s', '%(late_address)s');
insert into visit (visit_id, patient_id, date_started, creator, date_created, uuid)
  values (1, 5, '%(t)s', 3, '%(t)s', '%(visit)s');
insert into visit (visit_id, patient_id, date_started, creator, date_created, uuid)
  values (2, 5, '%(july)s', 3, '%(july)s', '%(visit2)s');
insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, date_created, uuid)
  values (1, 5, 1, '%(t)s', 3, '%(t)s', '%(enc1)s');
-- enc2: site user changed it in the export (2 Mar); on the target Central changed it later (post-merge)
insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, date_created,
                       changed_by, date_changed, uuid)
  values (2, 5, 1, '%(t)s', 3, '%(t)s', 3, '%(later)s', '%(enc2)s');
-- another site's record: its own site user was mapped to Central rjeanty too (same date on purpose)
insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, date_created, uuid)
  values (3, 5, 1, '%(t)s', 3, '%(t)s', '%(enc_other_site)s');
insert into encounter_provider (encounter_id, provider_id, encounter_role_id, creator, date_created, uuid)
  values (1, 1, 1, 3, '%(t)s', '%(ep1)s'), (1, 1, 1, 3, '%(later)s', '%(ep_late)s'),
         (1, 2, 1, 3, '%(t)s', '%(ep_other)s');
insert into obs (person_id, concept_id, encounter_id, obs_datetime, creator, date_created, uuid) values
  (5, 1, 1, '%(t)s', 3, '%(t)s', '%(obs1)s'),
  (5, 1, 1, '%(t)s', 4, '%(t)s', '%(obs2)s');
insert into obs (person_id, concept_id, encounter_id, obs_datetime, creator, date_created,
                 voided, voided_by, date_voided, uuid)
  values (5, 1, 1, '%(t)s', 3, '%(t)s', 1, 3, '%(later)s', '%(obs3)s');
insert into orders (concept_id, orderer, patient_id, encounter_id, creator, date_created, uuid)
  values (1, 1, 5, 1, 3, '%(t)s', '%(order)s');
insert into medication_dispense (patient_id, encounter_id, concept, dispenser, creator, date_created, uuid)
  values (5, 1, 1, 1, 3, '%(t)s', '%(dispense)s');
set foreign_key_checks = 1;
""" % dict(
        login_ms=LOGIN_MS, t=LOCAL_T, t2=LOCAL_T2, july=LOCAL_JULY, visit2=S.visit2_uuid, dispense=S.dispense_uuid, later=LATER, patient=S.patient_uuid, visit=S.visit_uuid, enc1=S.enc1_uuid,
        enc2=S.enc2_uuid, obs1=S.obs1_uuid, obs2=S.obs2_uuid, obs3=S.obs3_uuid, order=S.order_uuid,
        role=S.role_uuid, concept=S.concept_uuid, central_user=S.central_user_uuid,
        central_prov=S.central_provider_uuid, wilner=S.wilner_uuid, ep_late=S.late_ep_uuid,
        p_admin=uid('p-admin'), p_int=uid('p-int'), p_central=S.central_person_uuid, p_wilner=uid('wilner-person'),
        n_central=uid('n-central'), n_patient=uid('name-1'), u_admin=uid('u-admin'), u_int=uid('u-int'),
        r1=uid('role-1'), r2=S.provider_user_role_uuid, pr=S.provider_role_uuid, ep1=uid('ep-1'),
        other_prov=S.other_provider_uuid, phone_type=S.phone_type_uuid, enc_other_site=S.other_site_enc_uuid,
        ep_other=S.other_ep_uuid, address=S.address_uuid, late_address=S.late_address_uuid)
    return FakeSite(tmp / 'settings.ini', tmp / 'cange.csv', exp, seed)


def _add_merge(site: FakeSite, name: str):
    """Append a merge to the settings' [general] merges list."""
    ini = site.settings_path
    lines = ini.read_text().split('\n')
    ini.write_text('\n'.join(l + ',' + name if l.startswith('merges = ') else l for l in lines))


def add_second_provider(site: FakeSite) -> str:
    """The Cange site person had a second provider record (not in the CSV), which step 08 mapped onto P too: its
    _provider.json (same person), a line in cange_provider_mappings.csv, and an export encounter (encounter
    provider of that provider) and order (orderer). Returns the seed SQL of those records on the target, as the
    import left them (creator X, provider / orderer P, the export's dates)."""
    S = FakeSite
    mapped = site.export_dir / 'mapped_to_existing'
    _write(mapped / (S.second_provider_uuid + '_provider.json'),
           {'uuid': S.second_provider_uuid, 'identifier': 'rjeanty2', 'person': {'uuid': S.site_person_uuid},
            **_audit(S.site_user_uuid)})
    _write(site.export_dir / 'p2_patient.json', {
        'patient': {'uuid': S.patient_uuid, **_audit(S.wilner_uuid)},
        'encounters': [{'uuid': S.second_enc_uuid, **_audit(S.site_user_uuid),
                        'encounterProviders': [{'provider': _ref(S.second_provider_uuid),
                                                'encounterRole': _ref(S.role_uuid), **_audit(S.site_user_uuid)}],
                        'obs': []}],
        'drugOrders': [{'uuid': S.second_order_uuid, 'orderer': _ref(S.second_provider_uuid),
                        **_audit(S.wilner_uuid)}]})
    with open(site.settings_path.parent / 'cange_provider_mappings.csv', 'a') as f:
        f.write('%s rjeanty2,%s\n' % (S.second_provider_uuid, S.central_provider_uuid))
    return """
insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, date_created, uuid)
  values (9, 5, 1, '%(t)s', 3, '%(t)s', '%(enc)s');
insert into encounter_provider (encounter_id, provider_id, encounter_role_id, creator, date_created, uuid)
  values (9, 1, 1, 3, '%(t)s', '%(ep)s');
insert into orders (concept_id, orderer, patient_id, encounter_id, creator, date_created, uuid)
  values (1, 1, 5, 9, 4, '%(t)s', '%(order)s');
""" % dict(t=LOCAL_T, enc=S.second_enc_uuid, ep=S.second_ep_uuid, order=S.second_order_uuid)


def add_other_person_provider(site: FakeSite):
    """Another person's provider at Cange (no CSV row), mapped onto P in cange_provider_mappings.csv: the Cange row
    must be refused."""
    S = FakeSite
    _write(site.export_dir / 'mapped_to_existing' / (S.stranger_provider_uuid + '_provider.json'),
           {'uuid': S.stranger_provider_uuid, 'person': {'uuid': uid('site-stranger-person')},
            **_audit(S.site_user_uuid)})
    with open(site.settings_path.parent / 'cange_provider_mappings.csv', 'a') as f:
        f.write('%s other,%s\n' % (S.stranger_provider_uuid, S.central_provider_uuid))


HSN_EXPORT_T = '2026-11-20T15:00:00.000+0000'   # 10:00 local (UTC-5): after the Cange merge, before HSN's
HSN_LOCAL_T = '2026-11-20 10:00:00'


def add_hsn(site: FakeSite, same_person: bool = True) -> str:
    """Add a second site, HSN: the same person (same_person_as cange), case 2, its own site ids and export, and
    its user and provider mapping files (the HSN site user / provider onto Central rjeanty). The export has one
    encounter by the HSN user with the HSN provider. Returns the seed SQL of that encounter on the target, as the
    HSN import left it (creator X, provider P, dated after the Cange merge)."""
    S = FakeSite
    tmp = site.settings_path.parent
    _write(site.export_dir.parent / 'export-hsn' / 'mapped_to_existing' / (S.hsn_user_uuid + '_user.json'),
           {'uuid': S.hsn_user_uuid, 'person': {'uuid': S.hsn_person_uuid}, **_audit(S.wilner_uuid)})
    _write(site.export_dir.parent / 'export-hsn' / 'h1_patient.json', {
        'patient': {'uuid': S.patient_uuid, **_audit(S.wilner_uuid)},
        'encounters': [{'uuid': S.hsn_enc_uuid, **_audit(S.hsn_user_uuid, HSN_EXPORT_T),
                        'encounterProviders': [{'provider': _ref(S.hsn_provider_uuid),
                                                'encounterRole': _ref(S.role_uuid),
                                                **_audit(S.hsn_user_uuid, HSN_EXPORT_T)}],
                        'obs': []}]})
    (tmp / 'hsn.csv').write_text(
        'username,case,new_username,reuse_account_uuid,same_person_as,central_user_uuid,central_provider_uuid,'
        'site_user_uuid,site_person_uuid,site_provider_uuid\n'
        'rjeanty,2,,,%s,%s,%s,%s,%s,%s\n' % ('cange' if same_person else '', S.central_user_uuid, S.central_provider_uuid, S.hsn_user_uuid,
                                                 S.hsn_person_uuid, S.hsn_provider_uuid))
    (tmp / 'hsn_user_mappings.csv').write_text('%s rjeanty,%s\n' % (S.hsn_user_uuid, S.central_user_uuid))
    (tmp / 'hsn_provider_mappings.csv').write_text('%s rjeanty,%s\n' % (S.hsn_provider_uuid,
                                                                       S.central_provider_uuid))
    with open(site.settings_path, 'a') as f:
        f.write('\n[hsn]\nretired_log = none\ncsv = hsn.csv\nexports = export-hsn\nmerge_time = 2026-12-10T02:18Z\nfacility = Test Clinic\n'
                'user_mappings = hsn_user_mappings.csv\nprovider_mappings = hsn_provider_mappings.csv\n')
    _add_merge(site, 'hsn')
    return """
insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, date_created, uuid)
  values (8, 5, 1, '%(t)s', 3, '%(t)s', '%(enc)s');
insert into encounter_provider (encounter_id, provider_id, encounter_role_id, creator, date_created, uuid)
  values (8, 1, 1, 3, '%(t)s', '%(ep)s');
""" % dict(t=HSN_LOCAL_T, enc=S.hsn_enc_uuid, ep=S.hsn_ep_uuid)


CENTRAL_ENC_T = '2025-05-01 08:00:00'   # before the merge: the real Central rjeanty's own work
SITE_PASSWORD_HASH = 'a1' * 64          # made-up stand-ins for what HAI-1321 copied onto X
SITE_PASSWORD_SALT = 'b2' * 64
X_LOCATIONS = 'loc-uuid-a,loc-uuid-b'


def case2_seed_sql() -> str:
    """Case 2 state on top of the seed: X (Central rjeanty) carries the site person's login (password, secret
    question, 2FA, allowed locations, an extra role), has a pre-merge encounter of its own, and created an
    encounter with an obs and an encounter provider after the merge (the site person logging in as X)."""
    S = FakeSite
    return """
insert into role (role, description, uuid) values ('Data Clerk', 'entry', '%(r3)s');
insert into user_role (user_id, role) values (3, 'Data Clerk');
update users set password = '%(hash)s', salt = '%(salt)s', secret_question = 'q', secret_answer = 'a'
  where user_id = 3;
insert into user_property (user_id, property, property_value) values
  (3, 'authentication.secondaryType', 'totp'), (3, 'authentication.totp.secret', 'made-up-secret'),
  (3, 'allowedVisitLocations', '%(locs)s');
insert into location (location_id, name, creator, date_created, uuid)
  values (1, 'Test Clinic', 1, '2020-01-01 00:00:00', '%(late_loc)s');
insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, date_created, uuid) values
  (4, 5, 1, '%(central_t)s', 3, '%(central_t)s', '%(central_enc)s');
insert into encounter (encounter_id, patient_id, visit_id, location_id, encounter_datetime, creator, date_created,
                       uuid)
  values (5, 5, 1, 1, '%(later)s', 3, '%(later)s', '%(late_enc)s');
insert into encounter_provider (encounter_id, provider_id, encounter_role_id, creator, date_created, uuid)
  values (5, 1, 1, 3, '%(later)s', '%(late_enc_ep)s');
insert into obs (person_id, concept_id, encounter_id, obs_datetime, creator, date_created, uuid)
  values (5, 1, 5, '%(later)s', 3, '%(later)s', '%(late_obs)s');
""" % dict(r3=S.clerk_role_uuid, hash=SITE_PASSWORD_HASH, salt=SITE_PASSWORD_SALT, locs=X_LOCATIONS,
           central_t=CENTRAL_ENC_T, later=LATER, central_enc=S.central_enc_uuid, late_enc=S.late_enc_uuid,
           late_enc_ep=S.late_enc_ep_uuid, late_obs=S.late_obs_uuid, late_loc=S.late_location_uuid)


def since_merge_extras_sql() -> str:
    """For the full log / undo checks of case 2: an appointment (Bahmni patient_appointment and its provider) booked
    for P by X after the merge, and the site's imported encounter provider ep-1 with its date_created shifted by an
    hour by the import (it still moves by the window)."""
    return """
insert into patient_appointment (patient_appointment_id, provider_id, appointment_number, patient_id, start_date_time,
                                 status, appointment_kind, creator, date_created, uuid)
  values (11, 1, '0011', 5, '%(later)s', 'Scheduled', 'Scheduled', 3, '%(later)s', '%(appt)s');
insert into patient_appointment_provider (patient_appointment_id, provider_id, response, creator, date_created, uuid)
  values (11, 1, 'ACCEPTED', 3, '%(later)s', '%(appt_prov)s');
update encounter_provider set date_created = date_add(date_created, interval 1 hour) where uuid = '%(ep1)s';
""" % dict(later=LATER, appt=uid('appt-since-merge'), appt_prov=uid('appt-prov-since-merge'), ep1=uid('ep-1'))


SSPE_EXPORT_T = '2026-12-01T15:00:00.000+0000'   # 10:00 local: after the Cange merge, before SSPE's
SSPE_LOCAL_T = '2026-12-01 10:00:00'


def add_sspe(site: FakeSite):
    """Add a later site, SSPE (merged 2026-12-21), with no CSV rows: its import mapped another person's user and
    provider onto Central rjeanty, so the target has an SSPE encounter (and encounter provider) dated after the
    Cange merge under X / P. Returns the seed SQL for those target rows."""
    S = FakeSite
    tmp = site.settings_path.parent
    exp = tmp / 'export-sspe'
    _write(exp / 's1_patient.json', {
        'patient': {'uuid': S.patient_uuid, **_audit(S.wilner_uuid)},
        'encounters': [{'uuid': S.sspe_enc_uuid, **_audit(S.sspe_user_uuid, SSPE_EXPORT_T),
                        'encounterProviders': [{'provider': _ref(S.sspe_provider_uuid),
                                                'encounterRole': _ref(S.role_uuid),
                                                **_audit(S.sspe_user_uuid, SSPE_EXPORT_T)}],
                        'obs': []}]})
    (tmp / 'sspe.csv').write_text(
        'username,case,new_username,reuse_account_uuid,same_person_as,central_user_uuid,central_provider_uuid,'
        'site_user_uuid,site_person_uuid,site_provider_uuid\n')
    (tmp / 'sspe_user_mappings.csv').write_text('%s rjeanty,%s\n' % (S.sspe_user_uuid, S.central_user_uuid))
    (tmp / 'sspe_provider_mappings.csv').write_text('%s rjeanty,%s\n' % (S.sspe_provider_uuid,
                                                                        S.central_provider_uuid))
    with open(site.settings_path, 'a') as f:
        f.write('\n[sspe]\nretired_log = none\ncsv = sspe.csv\nexports = export-sspe\nmerge_time = 2026-12-21T23:54Z\n'
                'facility = Other Clinic\nuser_mappings = sspe_user_mappings.csv\n'
                'provider_mappings = sspe_provider_mappings.csv\n')
    _add_merge(site, 'sspe')
    return """
insert into encounter (encounter_id, patient_id, visit_id, encounter_datetime, creator, date_created, uuid)
  values (7, 5, 1, '%(t)s', 3, '%(t)s', '%(enc)s');
insert into encounter_provider (encounter_id, provider_id, encounter_role_id, creator, date_created, uuid)
  values (7, 1, 1, 3, '%(t)s', '%(ep)s');
""" % dict(t=SSPE_LOCAL_T, enc=S.sspe_enc_uuid, ep=S.sspe_ep_uuid)


HSN_LOGIN_MS = 1797000000000   # 2026-12-11T14:40Z: after the HSN merge (2026-12-10T02:18Z)


def add_retire_hsn(site: FakeSite, records: bool = False, in_log: bool = True, cange_case: str = 'manual',
                   no_provider: bool = False) -> str:
    """Case retire: add HSN (add_hsn, not linked to Cange) with its row as `retire`. The HSN merge mapped its site
    user onto Central rjeanty (X) and reactivated X (X in HSN's retired_log unless in_log is False). Without
    `records` the HSN export has nothing of the HSN user or provider (only its _user.json), so there is nothing to
    move. With `no_provider` the HSN row has no provider uuids (HSN's provider_mappings still maps its provider,
    which has no _provider.json). The Cange row becomes `cange_case` (`manual` by default; '1' gets new_username
    rjeanty-cange). Returns the
    seed SQL (the HSN encounter on the target, only with `records`)."""
    S = FakeSite
    tmp = site.settings_path.parent
    seed = add_hsn(site, same_person=False)
    if not records:
        (site.export_dir.parent / 'export-hsn' / 'h1_patient.json').unlink()
        seed = ''
    hsn = tmp / 'hsn.csv'
    hsn.write_text(hsn.read_text().replace('rjeanty,2,,', 'rjeanty,retire,,'))
    if no_provider:
        hsn.write_text(hsn.read_text().replace(S.central_provider_uuid, '').replace(S.hsn_provider_uuid, ''))
    site.csv_path.write_text(site.csv_path.read_text().replace(
        'rjeanty,2,,,', 'rjeanty,%s,%s,,' % (cange_case, 'rjeanty-cange' if cange_case == '1' else '')))
    if in_log:
        (tmp / 'hsn_retired.csv').write_text('target_uuid,target_username,retire_reason\n%s,x,y\n'
                                             % S.central_user_uuid)
        ini = site.settings_path
        ini.write_text(ini.read_text().replace('[hsn]\nretired_log = none\n', '[hsn]\nretired_log = hsn_retired.csv\n'))
    return seed

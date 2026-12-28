-- Read-only dump of the target (ZL Central) users, providers and their names for check_user_mappings.py (HAI-1348).
-- Plain SQL (works on MySQL 5.6 and later). Run it in batch mode without column names, e.g.:
--   mysql -N -B --default-character-set=utf8 -u <user> -p <db> < target-users.sql > target-users.tsv
-- (-B escapes tabs and newlines in values and prints NULL for null; the script undoes both. Don't add -r.)
-- The output holds staff names and emails: keep it on your own machine and delete it when done.
-- Rows, by their first column:
--   U  user uuid, username, email, retired, person uuid, gender
--   P  provider uuid, identifier, provider name, retired, person uuid, gender, provider role uuid
--   N  person uuid, given, middle, family, family2   (non-voided names of the people above)
--   A  person uuid, attribute type uuid, attribute type name, value   (non-voided attributes of the people above;
--      the script uses the phone ones)
--   R  provider role uuid, name   (providermanagement module)
--   L  user uuid, lastLoginTimestamp user property

select 'U', u.uuid, u.username, u.email, u.retired, p.uuid, p.gender
from users u left join person p on p.person_id = u.person_id;

select 'P', pr.uuid, pr.identifier, pr.name, pr.retired, p.uuid, p.gender, r.uuid
from provider pr left join person p on p.person_id = pr.person_id
left join providermanagement_provider_role r on r.provider_role_id = pr.provider_role_id;

select 'N', p.uuid, n.given_name, n.middle_name, n.family_name, n.family_name2
from person_name n join person p on p.person_id = n.person_id
where n.voided = 0
  and (exists (select 1 from users u where u.person_id = n.person_id)
       or exists (select 1 from provider pr where pr.person_id = n.person_id));

select 'A', p.uuid, t.uuid, t.name, a.value
from person_attribute a join person p on p.person_id = a.person_id
join person_attribute_type t on t.person_attribute_type_id = a.person_attribute_type_id
where a.voided = 0
  and (exists (select 1 from users u where u.person_id = a.person_id)
       or exists (select 1 from provider pr where pr.person_id = a.person_id));

select 'R', r.uuid, r.name from providermanagement_provider_role r;

select 'L', u.uuid, up.property_value
from user_property up join users u on u.user_id = up.user_id
where up.property = 'lastLoginTimestamp';

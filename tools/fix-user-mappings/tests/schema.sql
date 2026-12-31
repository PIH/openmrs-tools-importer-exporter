-- Minimal OpenMRS 2.x schema (MySQL 5.6, InnoDB) for the fix-user-mappings integration tests.
-- Generated shape: audit columns and real foreign keys to users/provider as in OpenMRS.
-- users and person reference each other, so foreign key checks are off while loading.
set foreign_key_checks = 0;

create table users (
  user_id int not null auto_increment,
  system_id varchar(50) not null,
  username varchar(50) null,
  password varchar(128) null,
  salt varchar(128) null,
  secret_question varchar(255) null,
  secret_answer varchar(255) null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  person_id int not null,
  retired tinyint(1) not null default 0, retired_by int null, date_retired datetime null, retire_reason varchar(255) null,
  uuid char(38) not null,
  primary key (user_id),
  unique key system_id (system_id),
  unique key users_username (username),
  unique key users_uuid (uuid),
  constraint fk_users_creator foreign key (creator) references users (user_id),
  constraint fk_users_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_users_retired_by foreign key (retired_by) references users (user_id),
  constraint fk_users_person foreign key (person_id) references person (person_id)
) engine=InnoDB default charset=utf8;

create table person (
  person_id int not null auto_increment,
  gender varchar(50) null,
  birthdate date null,
  dead tinyint(1) not null default 0,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (person_id),
  unique key person_uuid (uuid),
  constraint fk_person_creator foreign key (creator) references users (user_id),
  constraint fk_person_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_person_voided_by foreign key (voided_by) references users (user_id)
) engine=InnoDB default charset=utf8;

create table person_name (
  person_name_id int not null auto_increment,
  person_id int not null,
  preferred tinyint(1) not null default 0,
  given_name varchar(50) null,
  middle_name varchar(50) null,
  family_name varchar(50) null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (person_name_id),
  unique key person_name_uuid (uuid),
  constraint fk_person_name_creator foreign key (creator) references users (user_id),
  constraint fk_person_name_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_person_name_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_person_name_person_id foreign key (person_id) references person (person_id)
) engine=InnoDB default charset=utf8;

create table person_address (
  person_address_id int not null auto_increment,
  person_id int null,
  preferred tinyint(1) not null default 0,
  city_village varchar(255) null,
  country varchar(50) null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (person_address_id),
  unique key person_address_uuid (uuid),
  constraint fk_person_address_creator foreign key (creator) references users (user_id),
  constraint fk_person_address_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_person_address_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_person_address_person_id foreign key (person_id) references person (person_id)
) engine=InnoDB default charset=utf8;

create table person_attribute_type (
  person_attribute_type_id int not null auto_increment,
  name varchar(50) not null,
  format varchar(50) null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  retired tinyint(1) not null default 0, retired_by int null, date_retired datetime null, retire_reason varchar(255) null,
  uuid char(38) not null,
  primary key (person_attribute_type_id),
  unique key person_attribute_type_uuid (uuid),
  constraint fk_person_attribute_type_creator foreign key (creator) references users (user_id),
  constraint fk_person_attribute_type_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_person_attribute_type_retired_by foreign key (retired_by) references users (user_id)
) engine=InnoDB default charset=utf8;

create table person_attribute (
  person_attribute_id int not null auto_increment,
  person_id int not null,
  value varchar(50) not null,
  person_attribute_type_id int not null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (person_attribute_id),
  unique key person_attribute_uuid (uuid),
  constraint fk_person_attribute_creator foreign key (creator) references users (user_id),
  constraint fk_person_attribute_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_person_attribute_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_person_attribute_person_id foreign key (person_id) references person (person_id),
  constraint fk_person_attribute_person_attribute_type_id foreign key (person_attribute_type_id) references person_attribute_type (person_attribute_type_id)
) engine=InnoDB default charset=utf8;

create table patient (
  patient_id int not null auto_increment,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  primary key (patient_id),
  constraint fk_patient_creator foreign key (creator) references users (user_id),
  constraint fk_patient_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_patient_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_patient_patient_id foreign key (patient_id) references person (person_id)
) engine=InnoDB default charset=utf8;

create table patient_identifier_type (
  patient_identifier_type_id int not null auto_increment,
  name varchar(50) not null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  retired tinyint(1) not null default 0, retired_by int null, date_retired datetime null, retire_reason varchar(255) null,
  uuid char(38) not null,
  primary key (patient_identifier_type_id),
  unique key patient_identifier_type_uuid (uuid),
  constraint fk_patient_identifier_type_creator foreign key (creator) references users (user_id),
  constraint fk_patient_identifier_type_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_patient_identifier_type_retired_by foreign key (retired_by) references users (user_id)
) engine=InnoDB default charset=utf8;

create table patient_identifier (
  patient_identifier_id int not null auto_increment,
  patient_id int not null,
  identifier varchar(50) not null,
  identifier_type int not null,
  preferred tinyint(1) not null default 0,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (patient_identifier_id),
  unique key patient_identifier_uuid (uuid),
  constraint fk_patient_identifier_creator foreign key (creator) references users (user_id),
  constraint fk_patient_identifier_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_patient_identifier_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_patient_identifier_patient_id foreign key (patient_id) references patient (patient_id),
  constraint fk_patient_identifier_identifier_type foreign key (identifier_type) references patient_identifier_type (patient_identifier_type_id)
) engine=InnoDB default charset=utf8;

create table providermanagement_provider_role (
  provider_role_id int not null auto_increment,
  name varchar(255) not null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  retired tinyint(1) not null default 0, retired_by int null, date_retired datetime null, retire_reason varchar(255) null,
  uuid char(38) not null,
  primary key (provider_role_id),
  unique key providermanagement_provider_role_uuid (uuid),
  constraint fk_providermanagement_provider_role_creator foreign key (creator) references users (user_id),
  constraint fk_providermanagement_provider_role_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_providermanagement_provider_role_retired_by foreign key (retired_by) references users (user_id)
) engine=InnoDB default charset=utf8;

create table provider (
  provider_id int not null auto_increment,
  person_id int null,
  name varchar(255) null,
  identifier varchar(255) null,
  provider_role_id int null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  retired tinyint(1) not null default 0, retired_by int null, date_retired datetime null, retire_reason varchar(255) null,
  uuid char(38) not null,
  primary key (provider_id),
  unique key provider_uuid (uuid),
  constraint fk_provider_creator foreign key (creator) references users (user_id),
  constraint fk_provider_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_provider_retired_by foreign key (retired_by) references users (user_id),
  constraint fk_provider_person_id foreign key (person_id) references person (person_id),
  constraint fk_provider_provider_role_id foreign key (provider_role_id) references providermanagement_provider_role (provider_role_id)
) engine=InnoDB default charset=utf8;

create table role (
  role varchar(50) not null,
  description varchar(255) null,
  uuid char(38) not null,
  primary key (role),
  unique key role_uuid (uuid)
) engine=InnoDB default charset=utf8;

create table user_role (
  user_id int not null,
  role varchar(50) not null,
  primary key (user_id, role),
  constraint fk_user_role_user foreign key (user_id) references users (user_id),
  constraint fk_user_role_role foreign key (role) references role (role)
) engine=InnoDB default charset=utf8;

create table user_property (
  user_id int not null,
  property varchar(100) not null,
  property_value varchar(255) not null,
  primary key (user_id, property),
  constraint fk_user_property_user foreign key (user_id) references users (user_id)
) engine=InnoDB default charset=utf8;

create table location (
  location_id int not null auto_increment,
  name varchar(255) not null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  retired tinyint(1) not null default 0, retired_by int null, date_retired datetime null, retire_reason varchar(255) null,
  uuid char(38) not null,
  primary key (location_id),
  unique key location_uuid (uuid),
  constraint fk_location_creator foreign key (creator) references users (user_id),
  constraint fk_location_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_location_retired_by foreign key (retired_by) references users (user_id)
) engine=InnoDB default charset=utf8;

create table visit (
  visit_id int not null auto_increment,
  patient_id int not null,
  visit_type_id int not null default 1,
  date_started datetime not null,
  date_stopped datetime null,
  location_id int null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (visit_id),
  unique key visit_uuid (uuid),
  constraint fk_visit_creator foreign key (creator) references users (user_id),
  constraint fk_visit_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_visit_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_visit_patient_id foreign key (patient_id) references patient (patient_id)
) engine=InnoDB default charset=utf8;

create table visit_attribute (
  visit_attribute_id int not null auto_increment,
  visit_id int not null,
  attribute_type_id int not null default 1,
  value_reference text not null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (visit_attribute_id),
  unique key visit_attribute_uuid (uuid),
  constraint fk_visit_attribute_creator foreign key (creator) references users (user_id),
  constraint fk_visit_attribute_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_visit_attribute_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_visit_attribute_visit_id foreign key (visit_id) references visit (visit_id)
) engine=InnoDB default charset=utf8;

create table encounter_role (
  encounter_role_id int not null auto_increment,
  name varchar(255) not null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  retired tinyint(1) not null default 0, retired_by int null, date_retired datetime null, retire_reason varchar(255) null,
  uuid char(38) not null,
  primary key (encounter_role_id),
  unique key encounter_role_uuid (uuid),
  constraint fk_encounter_role_creator foreign key (creator) references users (user_id),
  constraint fk_encounter_role_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_encounter_role_retired_by foreign key (retired_by) references users (user_id)
) engine=InnoDB default charset=utf8;

create table encounter (
  encounter_id int not null auto_increment,
  encounter_type int not null default 1,
  patient_id int not null,
  location_id int null,
  visit_id int null,
  encounter_datetime datetime not null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (encounter_id),
  unique key encounter_uuid (uuid),
  constraint fk_encounter_creator foreign key (creator) references users (user_id),
  constraint fk_encounter_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_encounter_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_encounter_patient_id foreign key (patient_id) references patient (patient_id),
  constraint fk_encounter_visit_id foreign key (visit_id) references visit (visit_id)
) engine=InnoDB default charset=utf8;

create table encounter_provider (
  encounter_provider_id int not null auto_increment,
  encounter_id int not null,
  provider_id int not null,
  encounter_role_id int not null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (encounter_provider_id),
  unique key encounter_provider_uuid (uuid),
  constraint fk_encounter_provider_creator foreign key (creator) references users (user_id),
  constraint fk_encounter_provider_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_encounter_provider_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_encounter_provider_encounter_id foreign key (encounter_id) references encounter (encounter_id),
  constraint fk_encounter_provider_provider_id foreign key (provider_id) references provider (provider_id),
  constraint fk_encounter_provider_encounter_role_id foreign key (encounter_role_id) references encounter_role (encounter_role_id)
) engine=InnoDB default charset=utf8;

create table concept (
  concept_id int not null auto_increment,
  short_name varchar(255) null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  retired tinyint(1) not null default 0, retired_by int null, date_retired datetime null, retire_reason varchar(255) null,
  uuid char(38) not null,
  primary key (concept_id),
  unique key concept_uuid (uuid),
  constraint fk_concept_creator foreign key (creator) references users (user_id),
  constraint fk_concept_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_concept_retired_by foreign key (retired_by) references users (user_id)
) engine=InnoDB default charset=utf8;

create table obs (
  obs_id int not null auto_increment,
  person_id int not null,
  concept_id int not null,
  encounter_id int null,
  obs_datetime datetime not null,
  obs_group_id int null,
  value_text text null,
  value_numeric double null,
  creator int not null, date_created datetime not null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (obs_id),
  unique key obs_uuid (uuid),
  constraint fk_obs_creator foreign key (creator) references users (user_id),
  constraint fk_obs_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_obs_person_id foreign key (person_id) references person (person_id),
  constraint fk_obs_concept_id foreign key (concept_id) references concept (concept_id),
  constraint fk_obs_encounter_id foreign key (encounter_id) references encounter (encounter_id)
) engine=InnoDB default charset=utf8;

create table orders (
  order_id int not null auto_increment,
  order_type_id int not null default 1,
  concept_id int not null,
  orderer int not null,
  patient_id int not null,
  encounter_id int not null,
  date_activated datetime null,
  creator int not null, date_created datetime not null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (order_id),
  unique key orders_uuid (uuid),
  constraint fk_orders_creator foreign key (creator) references users (user_id),
  constraint fk_orders_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_orders_orderer foreign key (orderer) references provider (provider_id),
  constraint fk_orders_patient_id foreign key (patient_id) references patient (patient_id),
  constraint fk_orders_encounter_id foreign key (encounter_id) references encounter (encounter_id)
) engine=InnoDB default charset=utf8;

create table medication_dispense (
  medication_dispense_id int not null auto_increment,
  patient_id int not null,
  encounter_id int null,
  concept int not null,
  dispenser int null,
  date_handed_over datetime null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (medication_dispense_id),
  unique key medication_dispense_uuid (uuid),
  constraint fk_medication_dispense_creator foreign key (creator) references users (user_id),
  constraint fk_medication_dispense_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_medication_dispense_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_medication_dispense_patient_id foreign key (patient_id) references patient (patient_id),
  constraint fk_medication_dispense_dispenser foreign key (dispenser) references provider (provider_id)
) engine=InnoDB default charset=utf8;

create table patient_program (
  patient_program_id int not null auto_increment,
  patient_id int not null,
  program_id int not null default 1,
  date_enrolled datetime null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (patient_program_id),
  unique key patient_program_uuid (uuid),
  constraint fk_patient_program_creator foreign key (creator) references users (user_id),
  constraint fk_patient_program_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_patient_program_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_patient_program_patient_id foreign key (patient_id) references patient (patient_id)
) engine=InnoDB default charset=utf8;

create table patient_state (
  patient_state_id int not null auto_increment,
  patient_program_id int not null,
  state int not null default 1,
  start_date date null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (patient_state_id),
  unique key patient_state_uuid (uuid),
  constraint fk_patient_state_creator foreign key (creator) references users (user_id),
  constraint fk_patient_state_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_patient_state_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_patient_state_patient_program_id foreign key (patient_program_id) references patient_program (patient_program_id)
) engine=InnoDB default charset=utf8;

create table allergy (
  allergy_id int not null auto_increment,
  patient_id int not null,
  severity_concept_id int null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (allergy_id),
  unique key allergy_uuid (uuid),
  constraint fk_allergy_creator foreign key (creator) references users (user_id),
  constraint fk_allergy_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_allergy_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_allergy_patient_id foreign key (patient_id) references patient (patient_id)
) engine=InnoDB default charset=utf8;

create table relationship (
  relationship_id int not null auto_increment,
  person_a int not null,
  relationship int not null default 1,
  person_b int not null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (relationship_id),
  unique key relationship_uuid (uuid),
  constraint fk_relationship_creator foreign key (creator) references users (user_id),
  constraint fk_relationship_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_relationship_voided_by foreign key (voided_by) references users (user_id),
  constraint fk_relationship_person_a foreign key (person_a) references person (person_id),
  constraint fk_relationship_person_b foreign key (person_b) references person (person_id)
) engine=InnoDB default charset=utf8;

create table patient_appointment (
  patient_appointment_id int not null auto_increment,
  provider_id int null,
  appointment_number varchar(50) not null,
  patient_id int not null,
  start_date_time datetime null, end_date_time datetime null,
  appointment_service_id int null, appointment_service_type_id int null,
  status varchar(45) not null,
  location_id int null,
  appointment_kind varchar(45) not null,
  comments varchar(255) null,
  related_appointment_id int null,
  priority varchar(45) null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (patient_appointment_id),
  unique key patient_appointment_uuid (uuid),
  constraint fk_patient_appointment_provider foreign key (provider_id) references provider (provider_id),
  constraint fk_patient_appointment_patient foreign key (patient_id) references patient (patient_id),
  constraint fk_patient_appointment_location foreign key (location_id) references location (location_id),
  constraint fk_patient_appointment_creator foreign key (creator) references users (user_id),
  constraint fk_patient_appointment_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_patient_appointment_voided_by foreign key (voided_by) references users (user_id)
) engine=InnoDB default charset=utf8;

create table patient_appointment_provider (
  patient_appointment_provider_id int not null auto_increment,
  patient_appointment_id int not null,
  provider_id int not null,
  response varchar(45) not null,
  comments varchar(255) null,
  creator int not null, date_created datetime not null,
  changed_by int null, date_changed datetime null,
  voided tinyint(1) not null default 0, voided_by int null, date_voided datetime null, void_reason varchar(255) null,
  uuid char(38) not null,
  primary key (patient_appointment_provider_id),
  unique key patient_appointment_provider_uuid (uuid),
  constraint fk_pap_appointment foreign key (patient_appointment_id) references patient_appointment (patient_appointment_id),
  constraint fk_pap_provider foreign key (provider_id) references provider (provider_id),
  constraint fk_pap_creator foreign key (creator) references users (user_id),
  constraint fk_pap_changed_by foreign key (changed_by) references users (user_id),
  constraint fk_pap_voided_by foreign key (voided_by) references users (user_id)
) engine=InnoDB default charset=utf8;

create table global_property (
  property varchar(255) not null,
  property_value text null,
  uuid char(38) not null,
  primary key (property),
  unique key global_property_uuid (uuid)
) engine=InnoDB default charset=utf8;

set foreign_key_checks = 1;

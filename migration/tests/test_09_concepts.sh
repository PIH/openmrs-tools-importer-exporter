# Tests for 09-build-concept-name-mappings (HAI-1307).
# Uuids: concept C<n>, names N<n>; _cu/_nu N -> 36-char uuids.
_cu() { printf '%08d-c000-0000-0000-000000000000' "$1"; }
_nu() { printf '%08d-d000-0000-0000-000000000000' "$1"; }
_clear10() { local db; for db in src_db tgt_db; do testdb.sh sql "$db" "delete from obs; delete from concept_name; delete from concept"; done; }
# _concept10 db N: concept N with uuid _cu N
_concept10() { testdb.sh sql "$1" "insert into concept(concept_id,datatype_id,class_id,creator,date_created,uuid) values($2,1,1,1,now(),'$(_cu "$2")')"; }
# _name10 db NAMEID CONCEPTID text locale type voided   (type NULL allowed)
_name10() {
  local t=$6 v=${7:-0}; [ "$t" = NULL ] || t="'$t'"
  testdb.sh sql "$1" "insert into concept_name(concept_name_id,concept_id,name,locale,creator,date_created,concept_name_type,voided,uuid) values($2,$3,'$4','$5',1,now(),$t,$v,'$(_nu "$2")')"
}
# _obs10 db NAMEID [voided]: obs with that coded name
_obs10() { testdb.sh sql "$1" "insert into obs(person_id,concept_id,obs_datetime,creator,date_created,uuid,value_coded_name_id,voided) values(1,1,now(),1,now(),uuid(),$2,${3:-0})"; }
_env10() { cp tests/fixtures/test.env "$WORKDIR/l.env"; }
_run10() { _env10; out=$(./09-build-concept-name-mappings.sh "$WORKDIR/l.env" 2>&1); rc=$?; }
_m10() { cat "$WORKDIR/mappings/$1"; }
_pair10() { # one concept on both sides
  _concept10 src_db 1; _concept10 tgt_db 1
}

test_missing_name_with_same_text_gets_mapping() { _clear10; _pair10
  _name10 src_db 11 1 Trichomonas en FULLY_SPECIFIED; _obs10 src_db 11
  _name10 tgt_db 21 1 Trichomonas en FULLY_SPECIFIED
  _run10; assert_eq 0 $rc "$out"
  assert_eq "$(_nu 11) Trichomonas,$(_nu 21)" "$(_m10 concept_name_mappings.csv)"
  assert_contains "$out" "Next: 10-build-lists.sh"
}
test_null_type_matches_null_type() { _clear10; _pair10
  _name10 src_db 11 1 Foo en NULL; _obs10 src_db 11; _name10 tgt_db 21 1 Foo en NULL
  _run10; assert_eq 0 $rc "$out"
  assert_eq "$(_nu 11) Foo,$(_nu 21)" "$(_m10 concept_name_mappings.csv)"
}
test_name_present_by_uuid_not_listed() { _clear10; _pair10
  _name10 src_db 11 1 Same en FULLY_SPECIFIED; _obs10 src_db 11
  testdb.sh sql tgt_db "insert into concept_name(concept_name_id,concept_id,name,locale,creator,date_created,voided,uuid) values(30,1,'Other','en',1,now(),0,'$(_nu 11)')"
  _run10; assert_eq 0 $rc "$out"
  assert_eq 0 "$(wc -l < "$WORKDIR/mappings/concept_name_mappings.csv" | tr -d ' ')"
  assert_not_contains "$(_m10 concept-names-no-candidate.csv)" "$(_nu 11)"
}
test_no_candidate_listed() { _clear10; _pair10
  _name10 src_db 11 1 Gone en FULLY_SPECIFIED; _obs10 src_db 11
  _name10 tgt_db 21 1 Different en FULLY_SPECIFIED
  _name10 tgt_db 22 1 Gone fr FULLY_SPECIFIED          # other locale
  _name10 tgt_db 23 1 Gone en SHORT                    # other type
  _name10 tgt_db 24 1 Gone en FULLY_SPECIFIED 1        # voided
  _run10; assert_eq 0 $rc "$out"
  assert_eq 0 "$(wc -l < "$WORKDIR/mappings/concept_name_mappings.csv" | tr -d ' ')"
  assert_contains "$(_m10 concept-names-no-candidate.csv)" "$(_nu 11),$(_cu 1),Gone,en,FULLY_SPECIFIED,0"
}
test_two_candidates_listed_not_mapped() { _clear10; _pair10
  _name10 src_db 11 1 Dup en FULLY_SPECIFIED; _obs10 src_db 11
  _name10 tgt_db 21 1 Dup en FULLY_SPECIFIED; _name10 tgt_db 22 1 Dup en FULLY_SPECIFIED
  _run10; assert_eq 0 $rc "$out"
  assert_eq 0 "$(wc -l < "$WORKDIR/mappings/concept_name_mappings.csv" | tr -d ' ')"
  assert_contains "$(_m10 concept-names-no-candidate.csv)" "$(_nu 11),$(_cu 1),Dup,en,FULLY_SPECIFIED,0,2"
}
test_candidate_must_be_on_same_concept() { _clear10; _pair10; _concept10 tgt_db 2; _concept10 src_db 2
  _name10 src_db 11 1 Same en FULLY_SPECIFIED; _obs10 src_db 11
  _name10 tgt_db 21 2 Same en FULLY_SPECIFIED
  _run10; assert_eq 0 $rc "$out"
  assert_eq 0 "$(wc -l < "$WORKDIR/mappings/concept_name_mappings.csv" | tr -d ' ')"
  assert_contains "$(_m10 concept-names-no-candidate.csv)" "$(_nu 11),"
}
test_only_names_of_nonvoided_obs() { _clear10; _pair10
  _name10 src_db 11 1 Unused en FULLY_SPECIFIED; _obs10 src_db 11 1
  _name10 src_db 12 1 Never en FULLY_SPECIFIED
  _run10; assert_eq 0 $rc "$out"
  assert_not_contains "$(_m10 concept-names-no-candidate.csv)" "$(_nu 11)"
  assert_not_contains "$(_m10 concept-names-no-candidate.csv)" "$(_nu 12)"
}
test_label_commas_replaced_and_special_chars() { _clear10; _pair10
  _name10 src_db 11 1 "A, b\\'c" en FULLY_SPECIFIED; _obs10 src_db 11
  _name10 tgt_db 21 1 "A, b\\'c" en FULLY_SPECIFIED
  _run10; assert_eq 0 $rc "$out"
  assert_eq "$(_nu 11) A  b'c,$(_nu 21)" "$(_m10 concept_name_mappings.csv)"
}
test_review_files_have_headers() { _clear10
  _run10; assert_eq 0 $rc "$out"
  assert_contains "$(head -n 1 "$WORKDIR/mappings/concept-names-no-candidate.csv")" "source_name_uuid,concept_uuid"
  [ ! -e "$WORKDIR/mappings/concept-mappings-voided-target.csv" ] || { echo "voided-target file written"; exit 1; }
}
test_prompt_auth_both_sides() { _clear10; _pair10
  _name10 src_db 11 1 Tri en FULLY_SPECIFIED; _obs10 src_db 11; _name10 tgt_db 21 1 Tri en FULLY_SPECIFIED
  printf 'pw-9f3k\n' > "$WORKDIR/pw"
  _env10; printf 'SOURCE_MYSQL_AUTH=prompt\nTARGET_MYSQL_AUTH=prompt\n' >> "$WORKDIR/l.env"
  out=$(MIGRATION_PROMPT_PW_FILE="$WORKDIR/pw" ./09-build-concept-name-mappings.sh "$WORKDIR/l.env" 2>&1); assert_eq 0 $? "$out"
  assert_contains "$(_m10 concept_name_mappings.csv)" "$(_nu 11) Tri,$(_nu 21)"
  assert_not_contains "$out" "pw-9f3k"
}
test_rerun_rewrites_mappings_file() { _clear10; _pair10
  _name10 src_db 11 1 Tri en FULLY_SPECIFIED; _obs10 src_db 11; _name10 tgt_db 21 1 Tri en FULLY_SPECIFIED
  mkdir -p "$WORKDIR/mappings"; printf '%s\n' "$(_nu 50) Hand,$(_nu 51)" > "$WORKDIR/mappings/concept_name_mappings.csv"
  _run10; assert_eq 0 $rc "$out"
  assert_eq "$(_nu 11) Tri,$(_nu 21)" "$(_m10 concept_name_mappings.csv)"
  assert_contains "$out" "lost when 09 runs again"
}

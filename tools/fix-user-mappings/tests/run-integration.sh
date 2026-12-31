#!/usr/bin/env bash
# Integration tests for fix-user-mappings against a throwaway MySQL 5.6 container.
# Uses ../../migration/tests/testdb.sh (container hai1309-test-mysql) and always removes the container.
set -euo pipefail
TOOL=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TESTDB="$TOOL/../../migration/tests/testdb.sh"
trap '"$TESTDB" down' EXIT
"$TESTDB" up
"$TESTDB" sql mysql "create database if not exists fixum_test character set utf8" >/dev/null
cd "$TOOL"
FIX_TEST_MYSQL="docker exec -i hai1309-test-mysql env MYSQL_PWD=pw-9f3k mysql -uroot fixum_test" \
  python3 -m unittest ${@:-test_integration}

"""Lock and unlock users on ZL Central while the fix runs (HAI-1349).

lock_users retires every active user except the acting user, ccIntegrationUser and the --keep names, with
LOCK_REASON, so nobody else can log in. unlock_users un-retires exactly the users carrying LOCK_REASON; users
retired for any other reason (the migration's 'Temp - migrating data', the fix's own reasons) are never touched.
Each runs in one transaction (a failure rolls back). Same model as migration/lib.sh lock_users and step 20.
"""
from typing import List, Optional, Tuple

from actions import _keep_stamps
from checks import NAME_RE
from db import Mysql, Schema, tagged

LOCK_REASON = 'Temp - HAI-1349 user fix'
ALWAYS_KEPT = ['ccIntegrationUser']
RETIRE_COLUMNS = ['retired', 'retired_by', 'date_retired', 'retire_reason']


class LockError(Exception):
    """A problem with the input (bad name, unknown acting user); the message never holds a username."""


def _q(value: str) -> str:
    if not NAME_RE.fullmatch(value):
        raise LockError('a user name has unexpected characters')
    return "'%s'" % value


def lock_users(db: Mysql, acting_user: str, keep: List[str], schema: Optional[Schema] = None) -> Tuple[int, int]:
    """Retire every active user except acting_user, ccIntegrationUser and `keep`.

    Returns (retired now, still active outside the keep list: expected 0). retired_by is the acting user.
    ON UPDATE CURRENT_TIMESTAMP columns of users (schema) keep their values, as in the fix's UPDATEs.
    """
    names = ', '.join(_q(n) for n in [acting_user] + ALWAYS_KEPT + list(keep))
    acting = _q(acting_user)
    where = "retired = 0 AND IFNULL(username, '') NOT IN (%s)" % names
    rows = db.run(
        "START TRANSACTION;"
        "SET @acting = (SELECT user_id FROM users WHERE username = %s);"
        "SELECT 'acting', @acting;"
        "UPDATE users SET retired = 1, retire_reason = '%s', retired_by = @acting, date_retired = NOW()%s "
        "WHERE @acting IS NOT NULL AND %s;"
        "SELECT 'retired', IF(@acting IS NULL, 0, ROW_COUNT());"
        "SELECT 'left', COUNT(*) FROM users WHERE %s;"
        "COMMIT;" % (acting, LOCK_REASON, _keep_stamps(schema, 'users', '', RETIRE_COLUMNS), where, where))
    if tagged(rows, 'acting')[0][0] is None:
        raise LockError('acting user not found on the target')
    return int(tagged(rows, 'retired')[0][0]), int(tagged(rows, 'left')[0][0])


def unlock_users(db: Mysql, schema: Optional[Schema] = None) -> int:
    """Un-retire the users retired with LOCK_REASON (clearing retired_by, date_retired, retire_reason); return how
    many. ON UPDATE CURRENT_TIMESTAMP columns of users (schema) keep their values."""
    rows = db.run(
        "START TRANSACTION;"
        "UPDATE users SET retired = 0, retired_by = NULL, date_retired = NULL, retire_reason = NULL%s "
        "WHERE retired = 1 AND retire_reason = '%s';"
        "SELECT 'unlocked', ROW_COUNT();"
        "COMMIT;" % (_keep_stamps(schema, 'users', '', RETIRE_COLUMNS), LOCK_REASON))
    return int(tagged(rows, 'unlocked')[0][0])

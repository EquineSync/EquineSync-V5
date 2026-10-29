"""Actual transaction-number validator with BSON values and synthetic sessions.

The fixture preserves the source's future-annotations context and compiles only
the owned function and its exception class. It does not import the application,
construct a native client/session, bind readiness or invoke any repair command.
"""
import ast
from pathlib import Path
from types import SimpleNamespace

from bson.int64 import Int64
import pytest


class Coercible:
    def __init__(self):
        self.conversions = 0

    def __int__(self):
        self.conversions += 1
        return 19


class ForeignInt(int):
    pass


class ForeignInt64(Int64):
    pass


class EqualityPretender(type):
    comparisons = 0

    def __eq__(cls, other):
        EqualityPretender.comparisons += 1
        return True


class IntegerPretender(metaclass=EqualityPretender):
    def __init__(self):
        self.comparisons = 0
        self.conversions = 0

    def __lt__(self, other):
        self.comparisons += 1
        return False

    def __int__(self):
        self.conversions += 1
        return 19


@pytest.fixture
def validator():
    source = Path(__file__).parents[1] / "core" / "account_memberships.py"
    tree = ast.parse(source.read_text())
    future = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "__future__"]
    errors = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "PrincipalStorageUnavailable"]
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_principal_transaction"]
    assert len(errors) == len(functions) == 1
    scope = {"__name__": "principal_native_number_subject"}
    exec(compile(ast.Module(body=[*future, *errors, *functions], type_ignores=[]), str(source), "exec"), scope)
    return SimpleNamespace(check=scope["_principal_transaction"], error=scope["PrincipalStorageUnavailable"])


def session_pair(number, *, delegated=False):
    client = object()
    db = SimpleNamespace(client=client)
    native = SimpleNamespace(_server_session=SimpleNamespace(transaction_id=number))
    session = SimpleNamespace(client=client, in_transaction=True)
    if delegated:
        session.delegate = native
    else:
        session._server_session = native._server_session
    return db, session


@pytest.mark.parametrize("delegated", [False, True], ids=["direct", "delegate"])
@pytest.mark.parametrize("number", [0, 19, Int64(0), Int64(19), Int64((1 << 63) - 1), 1 << 100],
                         ids=["int_zero", "int_positive", "bson_zero", "bson_positive", "bson_max", "large_builtin"])
def test_exact_supported_numbers_preserve_value_and_builtin_return(validator, number, delegated):
    db, session = session_pair(number, delegated=delegated)
    result = validator.check(db, session)
    assert type(result) is int
    assert result == number


@pytest.mark.parametrize("factory", [lambda: True, lambda: False, lambda: -1, lambda: Int64(-1),
                                     lambda: None, lambda: "19", lambda: 19.0, Coercible,
                                     lambda: ForeignInt(19), lambda: ForeignInt64(19)],
                         ids=["true", "false", "negative_int", "negative_bson", "none", "string", "float",
                              "coercible", "int_subclass", "bson_subclass"])
def test_unsupported_numbers_fail_without_coercion(validator, factory):
    number = factory()
    db, session = session_pair(number)
    with pytest.raises(validator.error, match="^principal_driver_unbound$"):
        validator.check(db, session)
    if type(number) is Coercible:
        assert number.conversions == 0


def test_foreign_type_equality_cannot_claim_an_allowed_type(validator):
    number = IntegerPretender()
    EqualityPretender.comparisons = 0
    db, session = session_pair(number)
    with pytest.raises(validator.error, match="^principal_driver_unbound$"):
        validator.check(db, session)
    assert EqualityPretender.comparisons == 0
    assert number.comparisons == number.conversions == 0


@pytest.mark.parametrize("missing", ["server_session", "transaction_id", "delegate"],
                         ids=["missing_server_session", "missing_transaction_id", "none_delegate"])
def test_missing_native_number_fails_closed(validator, missing):
    db, session = session_pair(Int64(19), delegated=missing == "delegate")
    if missing == "server_session":
        del session._server_session
    elif missing == "transaction_id":
        del session._server_session.transaction_id
    else:
        session.delegate = None
    with pytest.raises(validator.error, match="^principal_driver_unbound$"):
        validator.check(db, session)


@pytest.mark.parametrize("invalid", ["none_session", "missing_db_client", "none_db_client",
                                     "different_session_client", "missing_session_client", "inactive", "truthy_active"])
def test_client_session_and_active_transaction_identity_still_required(validator, invalid):
    db, session = session_pair(Int64(19), delegated=True)
    if invalid == "none_session":
        session = None
    elif invalid == "missing_db_client":
        del db.client
    elif invalid == "none_db_client":
        db.client = None
    elif invalid == "different_session_client":
        session.client = object()
    elif invalid == "missing_session_client":
        del session.client
    elif invalid == "inactive":
        session.in_transaction = False
    else:
        session.in_transaction = 1
    with pytest.raises(validator.error, match="^principal_session_mismatch$"):
        validator.check(db, session)

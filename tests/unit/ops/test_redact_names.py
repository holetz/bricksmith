"""Which names look like a secret's, and which secrets are masked inside a value under a harmless name."""

from __future__ import annotations

import time

import pytest

from bricksmith.ops.redact import redact_text, redact_value, sensitive_key
from tests.fixtures import redact_before_662 as before

STORAGE = "fs.azure.account.key.seeds.dfs.example.invalid"
HIDDEN = [
    "pwd", "db_pwd", "db-pwd", "dbPwd", "DB_PWD",
    "access_key", "access-key", "accessKey", "aws_access_key_id", "storageAccessKeys",
    "account_key", "account-key", "accountKey", "fs.azure.account.key",
    "encryption_key", "encryption-key", "encryptionKey",
    "signing_key", "signing-key", "signingKey",
    "sas", "blob_sas", "blob-sas", "blobSas", "sasUrl", "SAS_URL", "storageSASUrl",
    "connection_string", "connection-string", "connectionString", "CONNECTION_STRING", "conn_str", "connStr",
]  # fmt: skip
VISIBLE = [
    "primary_key", "primary-key", "primaryKey", "key_columns", "keyColumns", "partition_key", "partitionKey",
    "sort_key", "foreign_key", "idempotency_key", "region", "disaster_zone", "sasquatch", "connection_name",
    "connection_strategy", "connectionStrategy", "account", "account_id", "access_level", "encryption", "signing_date",
]  # fmt: skip


@pytest.mark.parametrize("name", HIDDEN)
def test_a_secret_name_hides_its_value(name: str) -> None:
    assert sensitive_key(name)
    assert redact_value({name: "frost-1234"}) == {name: "<redacted>"}


@pytest.mark.parametrize("name", VISIBLE)
def test_a_plain_name_keeps_its_value(name: str) -> None:
    assert not sensitive_key(name)
    assert redact_value({name: "north"}) == {name: "north"}


@pytest.mark.parametrize(
    "text",
    [
        "Server=db.example.invalid;User=ana;Pwd=frost-1234",
        "Endpoint=https://s.example.invalid;AccountName=seeds;AccountKey=frost-1234==",
        "Endpoint=sb://bus.example.invalid/;SharedAccessKey=frost-1234",
        "https://s.example.invalid/c/b?sv=2024-01-01&sig=frost-1234&se=2027",
        "--access-key=frost-1234",
        "encryptionKey: frost-1234",
        "signing_key = frost-1234",
        "dbPwd=frost-1234",
        "run dapi0123456789abcdef then frost",
    ],
)
def test_a_secret_inside_a_value_is_masked(text: str) -> None:
    out = redact_text(text)
    assert "frost-1234" not in out
    assert "dapi0123456789abcdef" not in out


@pytest.mark.parametrize("text", ["primary_key=id", "partition_key: day", "key_columns=a,b", "design=flat sig: two"])
def test_a_plain_assignment_stays(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize("unit", ["a.", "access_", "?sig", "pwd", "sas-", "connection-"])
def test_the_wider_rule_stays_fast_on_long_text(unit: str) -> None:
    text = unit * (32_768 // len(unit))
    start = time.perf_counter()
    redact_text(text)
    sensitive_key(text)
    assert time.perf_counter() - start < 5.0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("sas=frost-1234 next", "sas=<redacted> next"),
        ("blob-sas: frost-1234", "blob-sas: <redacted>"),
        ("blobSas=frost-1234", "blobSas=<redacted>"),
        ("SAS_URL=frost-1234", "SAS_URL=<redacted>"),
        ("connection_string=Server=a;Secret=b;Extra=frost-1234", "connection_string=<redacted>"),
        ("connection-string: Endpoint=sb://x/;Name=frost-1234", "connection-string: <redacted>"),
        ("connectionString=Server=a;Database=frost 1234", "connectionString=<redacted>"),
        ("conn_str=Server=a;Database=frost-1234\nrows: 3", "conn_str=<redacted>\nrows: 3"),
        ('connStr="Server=a;Database=frost 1234" retry=1', 'connStr="<redacted>" retry=1'),
        ('{"connection_string": "a;frost-1234", "ok": 1}', '{"connection_string": "<redacted>", "ok": 1}'),
        (f"{STORAGE}=frost-1234+/==", f"{STORAGE}=<redacted>"),
        ("spark.hadoop.fs.s3a.access.key: frost-1234", "spark.hadoop.fs.s3a.access.key: <redacted>"),
        ("fs.azure.sas.crate.seeds.example.invalid=frost-1234", "fs.azure.sas.crate.seeds.example.invalid=<redacted>"),
    ],
)  # fmt: skip
def test_the_value_of_a_sas_connection_string_or_storage_key_is_masked(text: str, expected: str) -> None:
    assert redact_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "primary_key=id", "partition_key=day", "disaster=flood", "DISASTER_ZONE=north", "sort keys: a, b",
        "connection_strategy=retry", "connection_name=warehouse", "sasquatch: big",
    ],
)  # fmt: skip
def test_a_name_that_only_resembles_one_keeps_its_value(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "unit",
    ["sas-", "a.", "account.", "connection_string=a;b\n", "connStr=x ", "conn_str='", "fs.azure.account.key.", "sas="],
)
def test_masking_stays_linear_on_200_000_characters(unit: str) -> None:
    text = unit * (200_000 // len(unit))
    start = time.perf_counter()
    redact_text(text, limit=len(text))
    assert time.perf_counter() - start < 5.0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("access_keys=frost-1234", "access_keys=<redacted>"),
        ("storageAccessKeys: frost-1234 next", "storageAccessKeys: <redacted> next"),
        ("API_KEYS=frost-1234", "API_KEYS=<redacted>"),
        ("secret_keys=frost-1234", "secret_keys=<redacted>"),
        ("access key: frost-1234", "access key: <redacted>"),
        ("Private Keys = frost-1234", "Private Keys = <redacted>"),
        ('{"api key": "frost-1234", "ok": 1}', '{"api key": "<redacted>", "ok": 1}'),
        ("connection string: Server=a;Name=frost-1234", "connection string: <redacted>"),
        ("Connection Strings = a;frost-1234", "Connection Strings = <redacted>"),
        ("the conn str: a;frost-1234\nrows: 3", "the conn str: <redacted>\nrows: 3"),
        ("connSTRValue=frost-1234", "connSTRValue=<redacted>"),
        ("CONN_STR_PROD=frost-1234", "CONN_STR_PROD=<redacted>"),
        ("CONNSTRS=frost-1234", "CONNSTRS=<redacted>"),
        ("CONNSTRINGURL=frost-1234", "CONNSTRINGURL=<redacted>"),
        ("clone https://frost-1234@host.example.invalid/x", "clone https://<redacted>@host.example.invalid/x"),
        ("git+ssh://frost@1234@host.example.invalid", "git+ssh://<redacted>@host.example.invalid"),
        ("https://token@host.example.invalid frost", "https://<redacted>@host.example.invalid frost"),
        ("access key: password: frost-1234", "access key: <redacted> <redacted>"),
        ("api_keys: secret = frost-1234", "api_keys: <redacted> = <redacted>"),
        ("access keys=https://u:pa,frost-1234@host", "access keys=<redacted>"),
    ],
)  # fmt: skip
def test_plural_and_spaced_names_and_a_bare_url_token_are_masked(text: str, expected: str) -> None:
    out = redact_text(text)
    assert out == expected
    assert "frost-1234" not in out
    assert redact_text(out) == expected


def test_a_bare_url_token_does_not_break_the_masking_of_a_row() -> None:
    assert redact_text("Row(frost: ://)@x end") == "Row(<redacted>)@x end"


@pytest.mark.parametrize("name", ["access_keys", "api keys", "private key", "connection strings", "CONN_STRS"])
def test_a_plural_or_spaced_secret_name_hides_its_value(name: str) -> None:
    assert redact_value({name: "frost-1234"}) == {name: "<redacted>"}


@pytest.mark.parametrize(
    "text",
    [
        "CONNECTION_STRATEGY=retry", "CONNECTION_STREAM=north", "connection strategy: retry", "keyspace=north",
        "access keyspace: north", "stringify=true", "connection stringify: on", "write to mail@host.example.invalid",
        "mail: ana@host.example.invalid", "ssh://git@host.example.invalid/x", "https://user@host.example.invalid",
        "https://host.example.invalid/users/ana@x.example",
        "https://host.example.invalid?email=ana@x.example",
        "jdbc:sqlserver://db.example.invalid;user=ana@seeds", "amqp://a.example.invalid,b@c",
        "abfss://seeds@crate.dfs.core.windows.net/x", "wasbs://seeds@crate.blob.core.windows.net/x",
    ],
)  # fmt: skip
def test_a_near_miss_stays_as_written(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "unit",
    [
        "access keys ", "access key:", "a.access ", "access_keys", "conn str", "STRA", "://a", "://a@",
        '"api keys" ', "private keys='", "connection string: a\\n", "a.b-",
    ],
)  # fmt: skip
def test_the_second_sweep_stays_linear_on_1_mb(unit: str) -> None:
    text = unit * (1_000_000 // len(unit))
    start = time.perf_counter()
    redact_text(text, limit=len(text))
    assert time.perf_counter() - start < 30.0


_EXCEPTED = [
    "STRATEGY", "STRATEGIES", "STRATEGIC", "STREAM", "STREAMS", "STREAMING", "STRUCTURE", "STRUCTURES", "STRUCTURED",
    "STRENGTH", "STRENGTHENED", "STRESS", "STRESSES", "STRICT", "STRICTNESS",
]  # fmt: skip


@pytest.mark.parametrize(
    "name",
    [
        "CONNSTRPROD", "CONNSTRDB", "connSTRDB", "CONN_STRPROD", "CONNECTION_STRPRIMARY", "CONNSTRSPROD",
        "CONNSTRSTAGE", "CONNSTREAST_PROD", "CONNSTRUAT", "CONNSTRSTR", "CONNSTRATEGYDB", "CONNECTION_STREAMPRD",
        "CONNSTRESSDB", "CONNSTRICTPROD", "CONNSTRATEGYValue", "PGCONNSTREU", "CONNSTRATE", "CONNSTRUCT",
    ],
)  # fmt: skip
def test_capitals_glued_to_str_that_spell_no_ordinary_word_stay_secret(name: str) -> None:
    assert sensitive_key(name)
    assert redact_value({name: "frost-1234"}) == {name: "<redacted>"}
    assert redact_text(f"{name}=frost-1234") == f"{name}=<redacted>"
    assert redact_text(f"{name}: a;frost-1234") == f"{name}: <redacted>"


@pytest.mark.parametrize("word", _EXCEPTED)
@pytest.mark.parametrize("shape", ["CONN_{}", "CONN{}", "DB_CONNECTION_{}", "connection{}_2", "my_CONN_{}_PROD"])
def test_an_ordinary_word_after_capitals_keeps_its_value(word: str, shape: str) -> None:
    name = shape.format(word)
    assert not sensitive_key(name)
    assert redact_text(f"{name}=north") == f"{name}=north"


_VALUES = [f"ab{sep}frost-1234" for sep in (";", ",", "&", " ", "; ", ", ")]
_VALUES += ["Server=h;Uid=u;Pwd=frost-1234", "Endpoint=sb://h/;K=frost-1234", "'ab;frost-1234'", '"ab frost-1234" x']
_SECRET_WORDS = [
    "PASS", "PASSWORD", "PASSWORDS", "PASSWD", "PASSPHRASE", "PASSCODE", "PWD", "SECRET", "SECRETS", "SECRET_KEY",
    "TOKEN", "TOKENS", "TOKEN_KEY", "API_KEY", "APIKEY", "API-KEYS", "CREDENTIAL", "CREDENTIALS", "AUTHORIZATION",
    "AUTH", "PRIVATE_KEY", "COOKIE", "DSN", "ACCESS_KEY", "ACCESS.KEY", "ACCESS_KEYS", "ACCOUNT_KEY",
    "ENCRYPTION_KEY", "SIGNING_KEY", "SAS", "CONNSTR", "CONN_STR", "CONN_STRS", "CONNECTION_STRING",
    "CONNECTION-STRINGS", "CONNSTRPROD", "token", "apiKey", "connStr",
]  # fmt: skip
_ALL_EXCEPTED = [
    *(f"STRATEG{end}" for end in ("Y", "IES", "IC", "ICAL", "ICALLY", "IST", "ISTS", "IZE", "IZES", "IZED", "IZING")),
    *(f"STREAM{end}" for end in ("", "S", "ED", "ING", "ER", "ERS")),
    *(f"STRUCTUR{end}" for end in ("E", "ES", "ED", "ING", "AL", "ALLY")),
    *(f"STRENGTH{end}" for end in ("", "S", "EN", "ENS", "ENED", "ENING", "ENER")),
    *(f"STRESS{end}" for end in ("", "ES", "ED", "ING", "FUL")),
    *(f"STRICT{end}" for end in ("", "LY", "NESS", "ER", "EST")),
]


def _assignments(name: str, turn: int) -> list[str]:
    """Every value under ``name``; the way the assignment is written takes turns, which keeps the product small."""
    heads = (f"{name}=", f"{name}: ", f"run {name} => ", f'"{name}": ', f"{{'{name}': ")
    return [heads[(turn + i) % len(heads)] + value for i, value in enumerate(_VALUES)]


@pytest.mark.parametrize("secret", _SECRET_WORDS)
def test_an_ordinary_word_beside_a_secret_word_hides_what_was_hidden_before(secret: str) -> None:
    for turn, word in enumerate(_ALL_EXCEPTED):
        conn = ("CONN_", "CONN", "connection.")[turn % 3]
        for name in (f"{conn}{word}_{secret}", f"{secret}_{conn}{word}"):
            assert sensitive_key(name), name
            for text in _assignments(name, turn):
                was = before.redact_text(text)
                assert "frost-1234" not in was, text
                assert redact_text(text) == was, text


def test_only_a_name_with_no_secret_word_shows_what_was_hidden_before() -> None:
    shown = set()
    names = [f"{conn}{word}{end}" for conn in ("CONN_", "db.CONN") for word in _ALL_EXCEPTED for end in ("", "_KEY")]
    for turn, name in enumerate(names):
        assert before.sensitive_key(name)
        assert not sensitive_key(name)
        shown |= {name for text in _assignments(name, turn) if redact_text(text) != before.redact_text(text)}
    assert shown == set(names)


@pytest.mark.parametrize("name", ["the token of CONN_STRICT", "CONN_STREAM access key", "api key CONNECTION_STRATEGY"])
def test_a_quoted_name_with_spaces_and_a_secret_word_hides_the_whole_value(name: str) -> None:
    for text in (f'"{name}": ab;frost-1234', f"'{name}' = ab, frost-1234"):
        assert "frost-1234" not in before.redact_text(text)
        assert redact_text(text) == before.redact_text(text)

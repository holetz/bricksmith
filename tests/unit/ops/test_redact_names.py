"""Which names look like a secret's, and which secrets are masked inside a value under a harmless name."""

from __future__ import annotations

import time

import pytest

from bricksmith.ops.redact import redact_text, redact_value, sensitive_key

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
        ("fs.azure.account.key.seeds.dfs.example.invalid=frost-1234+/==", "fs.azure.account.key.seeds.dfs.example.invalid=<redacted>"),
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

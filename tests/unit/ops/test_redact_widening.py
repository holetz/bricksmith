"""The forms added to ``redact_text`` for platform texts, each beside ordinary text that must not change."""

from __future__ import annotations

import time

import pytest

from bricksmith.ops.redact import redact_text, sensitive_key

SECRET = "frost-1234"  # noqa: S105 - an invented value


def _hidden(text: str, expected: str) -> None:
    out = redact_text(text)
    assert out == expected
    assert SECRET not in out
    assert redact_text(out) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"--access-keys {SECRET}", "--access-keys <redacted>"),
        (f"run --access-key {SECRET} --verbose", "run --access-key <redacted> --verbose"),
        (f"--aws-secret-key '{SECRET}'", "--aws-secret-key <redacted>"),
        ("--access-keys Ab3dEf", "--access-keys <redacted>"),
    ],
)
def test_a_key_given_to_a_flag_is_masked(text: str, expected: str) -> None:
    _hidden(text, expected)


@pytest.mark.parametrize(
    "text",
    [
        "use --access-keys to list them", "--access-key is required", "--access-keys <value>", "--access-key $KEY",
        "--secret-key ${SECRET_KEY}", "--access-keys --verbose", "--sort-key created_at1", "--primary-keys id1,id2",
    ],
)  # fmt: skip
def test_help_text_and_other_flags_keep_their_words(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"access_keys[0]={SECRET}", "access_keys[0]=<redacted>"),
        (f"secrets[12]: {SECRET}", "secrets[12]: <redacted>"),
        (f"access  key: {SECRET}", "access  key: <redacted>"),
        (f"connection  string: a;Name={SECRET}", "connection  string: <redacted>"),
        (f"secret  keys = {SECRET}", "secret  keys = <redacted>"),
    ],
)
def test_an_indexed_name_and_two_spaces_between_words_are_masked(text: str, expected: str) -> None:
    _hidden(text, expected)


def test_two_spaces_hide_the_value_of_a_field_name_too() -> None:
    assert sensitive_key("api  key")
    assert sensitive_key("connection  string")


@pytest.mark.parametrize(
    "text",
    ["rows[0]=north", "columns[1]: id", "keys[0]=a", "the access  keyspace: north", "connection  strategy: retry"],
)
def test_other_indexed_and_spaced_text_stays(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"connection_string:\n  Server=h;Name={SECRET}\nnext", "connection_string:\n  <redacted>\nnext"),
        (f'connectionString=\n"Endpoint=sb://h/;K={SECRET}"', "connectionString=\n<redacted>"),
    ],
)
def test_a_connection_text_on_the_next_line_is_masked(text: str, expected: str) -> None:
    _hidden(text, expected)


@pytest.mark.parametrize(
    "text",
    [
        "the connection string:\nSee the guide; then retry", "connection string:\nrows: 3",
        "connection_string:\n\nServer=h;x", "connection string:\nkey=value",
    ],
)  # fmt: skip
def test_ordinary_text_under_the_name_of_a_connection_string_stays(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"MY_TOKEN=ab;{SECRET}", "MY_TOKEN=<redacted>"),
        (f"MY_TOKEN=ab,{SECRET}", "MY_TOKEN=<redacted>"),
        (f"SECRET_KEY=ab&{SECRET}&more", "SECRET_KEY=<redacted>"),
        (f"MY_TOKEN=ab {SECRET}", "MY_TOKEN=<redacted>"),
        (f"export DB_PASSWORD=ab; {SECRET}", "export DB_PASSWORD=<redacted>"),
        (f"password: ab;{SECRET}", "password: <redacted>"),
        (f"run failed: token=ab,;{SECRET} now", "run failed: token=<redacted> now"),
        (f"TOKEN=ab {SECRET};timeout=30", "TOKEN=<redacted>;timeout=30"),
    ],
)
def test_a_secret_value_is_hidden_past_its_separators(text: str, expected: str) -> None:
    _hidden(text, expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a=1;token=x;b=2", "a=1;token=<redacted>;b=2"),
        ("?token=x&page=2", "?token=<redacted>&page=2"),
        ("https://h.example/p?token=x&debug", "https://h.example/p?token=<redacted>&debug"),
        ("token: expired, retry in 5s", "token: <redacted>, retry in 5s"),
        ("password: missing; set DB_PASSWORD", "password: <redacted>; set DB_PASSWORD"),
        ("secret: not found in scope prod, check the name", "secret: <redacted> found in scope prod, check the name"),
        ("password=x,user=ana", "password=<redacted>,user=ana"),
        ("secret=x;Endpoint=sb://h/", "secret=<redacted>;Endpoint=sb://h/"),
        ("TOKEN=abc;timeout=30", "TOKEN=<redacted>;timeout=30"),
        ("{token: x, page: 2}", "{token: <redacted>, page: 2}"),
        ("(token=x), next", "(token=<redacted>), next"),
    ],
)
def test_what_follows_another_setting_or_a_sentence_stays(text: str, expected: str) -> None:
    assert redact_text(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"https://h.example/p;auth={SECRET};x=2", "https://h.example/p;auth=<redacted>;x=2"),
        (f"https://h.example/x#sig={SECRET}", "https://h.example/x#sig=<redacted>"),
        (f"https://h.example/#a=1&cookie={SECRET}", "https://h.example/#a=1&cookie=<redacted>"),
        (f"https://h.example/#token={SECRET}", "https://h.example/#token=<redacted>"),
        (f"jdbc:x://h;Password={SECRET};db=a", "jdbc:x://h;Password=<redacted>;db=a"),
        (f"https:/h/p;dsn={SECRET}", "https:/h/p;dsn=<redacted>"),
    ],
)
def test_a_named_value_after_a_semicolon_or_in_a_fragment_of_an_address_is_masked(text: str, expected: str) -> None:
    _hidden(text, expected)


@pytest.mark.parametrize(
    "text",
    [
        "https://h.example/p;v=2#section-1", "https://h.example/p#author=ana", "https://h.example/path/barewordvalue",
        "a=1;auth=basic", "https://h.example/p?q=a;page=2", "see https://h.example/x; cookie=none",
    ],
)  # fmt: skip
def test_ordinary_addresses_stay(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "unit",
    [
        "token=a;", "PWD=a b", "--access-keys ", "--a-", "access_keys[0]=", "a.a:/", "https://h;a=1", "x:/;",
        "connection string:\nServer=a;", "token=a,,,,", "#a=", "PWD=a b\n", "token=a;b\n", "connection string:\n",
    ],
)  # fmt: skip
def test_the_added_forms_stay_linear_on_200_000_characters(unit: str) -> None:
    text = unit * (200_000 // len(unit))
    start = time.perf_counter()
    redact_text(text, limit=len(text))
    assert time.perf_counter() - start < 10.0


@pytest.mark.parametrize(
    "text",
    [
        'MY_TOKEN=x,connection string: "(frost-1234/', "secret: a,Row(Bearer ,frost-1234)",
        "--access-keys : frost-1234", "--access-keys =  frost-1234", "--access-keys password: frost-1234",
        '--access-keys connection_string="a frost-1234"', "PWD=h;}?[]access_keys: frost-1234",
    ],
)  # fmt: skip
def test_the_added_forms_never_uncover_what_another_rule_hides(text: str) -> None:
    assert SECRET not in redact_text(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("token: x;Xy9== next", "token: <redacted> next"), ("SECRET_KEY=ab;Xy9==", "SECRET_KEY=<redacted>")],
)
def test_the_padding_of_a_key_is_no_setting(text: str, expected: str) -> None:
    assert redact_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        f'MY_TOKEN=ab secret="line1\n{SECRET}"',
        f"MY_TOKEN=ab password='\n{SECRET}'",
        f'A_TOKEN=x;secret="l\n{SECRET}"',
        f'DB_PASSWORD=x PRIVATE_KEY="-----BEGIN KEY-----\n{SECRET}\n-----END KEY-----"',
        f"API_TOKEN=x passwords: [\n  '{SECRET}',\n]",
        f"MY_TOKEN=x db_password: |\n  {SECRET}",
        f"MY_TOKEN=x connection string:\nServer=x;Password={SECRET}",
        f'a_token=x;y secret="l\n{SECRET}"',
        f'token: ab,cd"secret="l\n{SECRET}"',
    ],
    ids=["quoted", "single-quoted", "glued", "pem", "list", "block", "next-line", "spaced", "after-comma"],
)
def test_the_extension_of_a_value_never_uncovers_one_that_closes_on_a_later_line(text: str) -> None:
    assert SECRET not in redact_text(text)


@pytest.mark.parametrize(
    ("text", "on_main"),
    [
        (
            f'"CONNECTION_STRATEGY access  key": password="line1\n{SECRET}"',
            '"CONNECTION_STRATEGY access  key": password="<redacted>"',
        ),
        (f"'CONN_STREAM api  key' = secret='l\n{SECRET}'", "'CONN_STREAM api  key' = secret='<redacted>'"),
        (
            f"\"CONNECTION_STRATEGY access  key\": passwords: [\n  '{SECRET}',\n]",
            '"CONNECTION_STRATEGY access  key": passwords: <redacted>',
        ),
    ],
    ids=["strategy", "stream", "list"],
)
def test_an_ordinary_word_beside_a_key_with_two_spaces_reads_as_on_main(text: str, on_main: str) -> None:
    # ``on_main`` is what ``main`` prints: there the outer name is ordinary, so the inner one hides its whole value.
    _hidden(text, on_main)


@pytest.mark.parametrize(
    "text",
    [
        "jdbc:spark://h:443/default;transportMode=http;ssl=1;AuthMech=3;httpPath=/sql/1",
        "https://h.example/x;authType=PAT;a=1",
    ],
)
def test_the_way_of_signing_in_of_an_address_stays_readable(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize("name", ["auth", "basic_auth", "Authorization", "Auth_AccessToken"])
def test_an_address_part_that_names_a_credential_is_still_masked(name: str) -> None:
    _hidden(f"https://h.example/x;{name}={SECRET}", f"https://h.example/x;{name}=<redacted>")


@pytest.mark.parametrize(
    ("text", "expected"),
    [("--api-key KEY", "--api-key <redacted>"), ("--api-key Key", "--api-key Key"), ("--api-key key", "--api-key key")],
)
def test_only_a_word_in_lower_case_or_capitalized_is_help_after_a_flag(text: str, expected: str) -> None:
    assert redact_text(text) == expected

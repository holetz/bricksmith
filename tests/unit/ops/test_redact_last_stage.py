"""The last stage of ``redact_text``: what it hides beyond the older rules, and the ordinary text it leaves alone."""

from __future__ import annotations

import time

import pytest

from bricksmith.ops.redact import redact_text

SECRET = "Frost-1234"  # noqa: S105 - an invented value
PKCS8 = "PRIVATE KEY"


def _begin(kind: str = PKCS8) -> str:
    """Return the begin line of a block; no file of the repository holds one, not even an invented one."""
    return f"-----BEGIN {kind}-----"


def _pem(kind: str = PKCS8, eol: str = "\n") -> str:
    """Return a block of ``kind`` with an invented body."""
    return eol.join((_begin(kind), SECRET, "abcd==", f"-----END {kind}-----"))


def _hidden(text: str, expected: str) -> None:
    out = redact_text(text)
    assert out == expected
    assert SECRET not in out
    assert redact_text(out) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"cli login --password {SECRET}", "cli login --password <redacted>"),
        (f"cli login --token {SECRET} --verbose", "cli login --token <redacted> --verbose"),
        (f"--db-password '{SECRET} two' -v", "--db-password <redacted> -v"),
        (f'--client-secret "a\\"{SECRET}" x', "--client-secret <redacted> x"),
        (f"-storepass {SECRET}", "-storepass <redacted>"),
        (f"--auth-key {SECRET}", "--auth-key <redacted>"),
        (f"--auth {SECRET} --dsn {SECRET}", "--auth <redacted> --dsn <redacted>"),
        (f"--password ab,{SECRET}, then", "--password <redacted>, then"),
        (f'--api-key ab"{SECRET}', "--api-key <redacted>"),
        (f"--api-key ab,{SECRET}", "--api-key <redacted>"),
        (f"--token \\\r\n  {SECRET}\r\nnext", "--token \\\r\n  <redacted>\r\nnext"),
        (f'{{"cmd":"cli --token {SECRET}","b":"y"}}', '{"cmd":"cli --token <redacted>","b":"y"}'),
        (f"--password {SECRET} --password {SECRET}", "--password <redacted> --password <redacted>"),
        ("--token TOKEN", "--token <redacted>"),
    ],
)
def test_the_word_after_a_flag_with_a_secret_name_is_masked(text: str, expected: str) -> None:
    _hidden(text, expected)


@pytest.mark.parametrize(
    "text",
    [
        "Pass --token to log in.", "The --password flag is required, and --token is optional.", "(see --token).",
        "Use --token (required) or --password.", "--token isn't set", "--token | --profile x1",
        '--token <value> --password $PASSWORD --secret "$SECRET"', "--password --verbose", "--password hunter",
        "--password-stdin host1", "--no-password db1", "--token-file /run/x1", "--max-tokens 4096", "--passes 3",
        "--tokenizer gpt2", "--author J0hn", "a non-password x1", '{"hint":"use --token ","b":"y"}',
    ],
)  # fmt: skip
def test_ordinary_text_about_a_flag_stays(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\\n"])
@pytest.mark.parametrize("kind", [PKCS8, f"RSA {PKCS8}", f"EC {PKCS8}", f"OPENSSH {PKCS8}", f"ENCRYPTED {PKCS8}"])
def test_the_block_of_a_private_key_is_masked_to_its_end_line(kind: str, eol: str) -> None:
    _hidden(f"read:{eol}{_pem(kind, eol)}{eol}done", f"read:{eol}<redacted>{eol}done")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"x\n{_begin()}\n{SECRET}\nmore", "x\n<redacted>"),
        (f"PRIVATE_KEY={_pem()}\nok", "PRIVATE_KEY=<redacted>\n<redacted>\n<redacted>\n<redacted>\nok"),
        (f"PRIVATE_KEY={_begin()}\r\n{SECRET}", "PRIVATE_KEY=<redacted>\r\n<redacted>"),
        (f"key: {_pem(f'RSA {PKCS8}')}\nok", "key: <redacted>\nok"),
        (f"private_key: {_pem()}\nok", "private_key: <redacted>\nok"),
        (f"{_pem()}\nmid\n{_pem(f'EC {PKCS8}')}", "<redacted>\nmid\n<redacted>"),
    ],
    ids=["no-end", "environment", "environment-no-end", "plain-name", "secret-name", "two"],
)
def test_a_private_key_is_masked_with_no_end_line_or_under_a_name(text: str, expected: str) -> None:
    out = redact_text(text)
    assert out == expected
    assert SECRET not in out


@pytest.mark.parametrize("kind", ["CERTIFICATE", "PUBLIC KEY", "RSA PUBLIC KEY"])
def test_a_certificate_and_a_public_key_stay(kind: str) -> None:
    assert redact_text(_pem(kind)) == _pem(kind)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f'password=ab"{SECRET} next', "password=<redacted> next"),
        (f"password=ab){SECRET}", "password=<redacted>"),
        (f'access_keys=ab"{SECRET}', "access_keys=<redacted>"),
        (f'password=ab"cd;{SECRET}', "password=<redacted>"),
        (f'password=ab"{SECRET}\r\npassword=ab){SECRET}', "password=<redacted>\r\npassword=<redacted>"),
    ],
)
def test_an_unquoted_value_goes_on_past_a_mark_before_a_letter_or_a_digit(text: str, expected: str) -> None:
    _hidden(text, expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"a":"password=x","b":"y"}', '{"a":"password=<redacted>","b":"y"}'),
        ('{"a":"password=x"}', '{"a":"password=<redacted>"}'),
        ('"password=x" is wrong', '"password=<redacted>" is wrong'),
        ("connect(password=x).run()", "connect(password=<redacted>).run()"),
        ("(token=x), next", "(token=<redacted>), next"),
    ],
)
def test_json_and_prose_keep_their_closing_marks(text: str, expected: str) -> None:
    assert redact_text(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"authKey={SECRET}", "authKey=<redacted>"),
        (f"AUTH_KEY={SECRET} two", "AUTH_KEY=<redacted>"),
        (f"x-auth-key: {SECRET}", "x-auth-key: <redacted>"),
        (f"auth key: {SECRET}", "auth key: <redacted>"),
        (f'{{"authKey": "{SECRET}", "b": 1}}', '{"authKey": "<redacted>", "b": 1}'),
        (f"https://h.example/x?authKey={SECRET}&b=2", "https://h.example/x?authKey=<redacted>&b=2"),
        (f"https://h.example/x;authKey={SECRET};b=2", "https://h.example/x;authKey=<redacted>;b=2"),
        (f'authKey="line1\r\n{SECRET}"', 'authKey="<redacted>"'),
    ],
)
def test_auth_key_is_a_secret_name(text: str, expected: str) -> None:
    _hidden(text, expected)


@pytest.mark.parametrize("text", ["author_key=x1", "auth keyspace: x1", "keyauth: x1", "authKeystone=x1"])
def test_a_name_that_only_looks_like_auth_key_stays(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f'password=("{SECRET}")', "password=<redacted>"),
        (f"{{'token': {{'v': '{SECRET}'}}, 'b': 1}}", "{'token': <redacted>, 'b': 1}"),
        (f"password: {{v: {SECRET}}} ok", "password: <redacted> ok"),
        (f"password={{'a': '}}', 'b': '{SECRET}'}} ok", "password=<redacted> ok"),
        (f"password={{v: it's {SECRET}}} ok", "password=<redacted> ok"),
        (f"token: {{a: 1, password: {{v: 1}}, b: {SECRET}}} ok", "token: <redacted> ok"),
        (f"jdbc:x://h;Pwd={{a;{SECRET}}};db=1", "jdbc:x://h;Pwd=<redacted>;db=1"),
        (f"MY_TOKEN={{a: 1, b: {SECRET}}}", "MY_TOKEN=<redacted>"),
        (f"password=x, password=(1, {SECRET}), n=(1, 2)", "password=<redacted>, password=<redacted>, n=(1, 2)"),
        (f"password=(1, {SECRET}", "password=<redacted>"),
        (f"secrets={{\r\n  'a': '{SECRET}'\r\n}}\r\nnext", "secrets=<redacted>\r\nnext"),
        (f"token=(\n  1,\n  '{SECRET}'\nnext", "token=<redacted>\nnext"),
        (f"token=ab\\\n{SECRET}\nnext", "token=<redacted>\nnext"),
        (f"token=ab\\\r\ncd\\\r\n{SECRET} next", "token=<redacted> next"),
    ],
)
def test_a_value_in_brackets_or_after_a_backslash_is_masked_whole(text: str, expected: str) -> None:
    _hidden(text, expected)


@pytest.mark.parametrize(
    ("text", "on_main"),
    [
        ("password=get()", "password=<redacted>)"),
        ("password=fetch(url, timeout=30)", "password=<redacted>, timeout=30)"),
        ("token=()", "token=<redacted>)"),
        ("password={}", "password=<redacted>"),
        ("tokens=[]", "tokens=[]"),
        ("connect(password=x, user=ana)", "connect(password=<redacted>, user=ana)"),
        ("  password=x, user=ana)", "  password=<redacted>, user=ana)"),
        ("tokens: {input: 3, output: 5}", "tokens: {input: 3, output: 5}"),
    ],
)
def test_a_call_an_empty_bracket_and_an_argument_read_as_before(text: str, on_main: str) -> None:
    assert redact_text(text) == on_main


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"cookie={SECRET}", "cookie=<redacted>"),
        (f"Cookie: session={SECRET}; b={SECRET} next", "Cookie: <redacted> next"),
        (f"Set-Cookie: s={SECRET}; Path=/; HttpOnly", "Set-Cookie: <redacted>; HttpOnly"),
        (f"{{'cookie': b'{SECRET}', 'b': 1}}", "{'cookie': <redacted>, 'b': 1}"),
        (f"cookie={{'s': '{SECRET}'}} ok", "cookie=<redacted> ok"),
        (f"https://h.example/x?cookie={SECRET}&b=2", "https://h.example/x?cookie=<redacted>&b=2"),
    ],
)
def test_the_value_of_a_cookie_is_masked(text: str, expected: str) -> None:
    _hidden(text, expected)


@pytest.mark.parametrize("text", ["cookie: none", "the cookie: missing, retry", "cookie_name=x1", "cookies: 3"])
def test_ordinary_text_about_a_cookie_stays(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "shape",
    ["--password {}", 'token=ab"{}', "password=('{}')", "authKey={}", "cookie={}", "secrets={{\n 'a': '{}'\n}}"],
)
@pytest.mark.parametrize("glue", [" ", "\n", "\r\n", ", ", "; "])
def test_a_shape_hides_its_value_beside_any_other(shape: str, glue: str) -> None:
    mine = shape.format(SECRET)
    for other in (f"--token {SECRET}", _pem(), f'password=("{SECRET}")', f"password: {{v: {SECRET}}}"):
        for parts in ([mine, other], [other, mine], [other, mine, other, mine]):
            assert SECRET not in redact_text(glue.join(parts), limit=5000), parts


def test_what_is_past_the_limit_stays_out_of_sight() -> None:
    # Masking makes the text shorter, and must not pull into sight what lies past the limit.
    out = redact_text(f"{_pem()}\n{'x' * 480}\ntail-of-the-text")
    assert out.startswith("<redacted>\nxxx")
    assert out.endswith("x…")
    assert "tail" not in out
    assert len(redact_text("--token a1 " * 45)) <= 500


@pytest.mark.parametrize("name", ["authKey", "cookie"])  # the older rules leave both alone
@pytest.mark.parametrize(("opener", "closer"), [("[", "]"), ("(", ")"), ("{", "}"), ('"', '"'), ("'", "'")])
@pytest.mark.parametrize("eol", ["\n", "\r\n", " "])
def test_a_value_that_closes_past_the_limit_pulls_nothing_into_view(
    name: str, opener: str, closer: str, eol: str
) -> None:
    text = f"{name}={opener}a,{eol}{'x' * 600}{closer} TAIL-9"
    assert "TAIL-9" in redact_text(text, limit=5000)
    for limit in (1, 9, 12, 20, 30, 300, 500, 600):
        out = redact_text(text, limit=limit)
        assert len(out) <= limit
        assert "TAIL" not in out
        assert not out.rstrip("…").endswith(" T")


@pytest.mark.parametrize(
    "unit",
    [
        "--token ", "--token a,,,,", '--token "', "-a.", f"{_begin()}\n", "-----BEGIN A ",
        f"PRIVATE_KEY={_begin()}\nab\n", "authKey=a;", "auth key ", "password=(\n", "password={a: ",
        "password=('a ", "password=(\"'`", 'password=a"b;b"b;b', "password=ab\\\n", "cookie={", "Cookie: a=1; ",
        'MY_TOKEN=(a "b\n', ";password=(a", "conn_str=(a\n", "password=x password=(a ",
    ],
)  # fmt: skip
def test_the_last_stage_stays_linear_on_200_000_characters(unit: str) -> None:
    text = unit * (200_000 // len(unit))
    start = time.perf_counter()
    redact_text(text, limit=len(text))
    assert time.perf_counter() - start < 10.0

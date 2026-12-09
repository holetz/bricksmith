"""The Genie consumer grants check on synthetic spaces with an in-memory grants port; no workspace."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import genie_grants as grants_check
from bricksmith.dab.genie import serialize
from bricksmith.dab.model import GeniePermission, GenieSpaceResource

if TYPE_CHECKING:
    from pathlib import Path

ANALYSTS = GeniePermission("CAN_RUN", group="analysts")
VIEWER = GeniePermission("CAN_VIEW", user="viewer@example.com")
REPORTER = GeniePermission("CAN_RUN", service_principal="00000000-0000-0000-0000-000000000001", api_caller=True)

BODY = {
    "data_sources": {
        "tables": [{"identifier": "main.sales.orders"}, {"identifier": "main.sales.customers"}],
        "metric_views": [{"identifier": "main.sales.revenue"}],
    },
    "instructions": {"sql_functions": [{"id": "f", "identifier": "ref.shared.fiscal_quarter"}]},
}
FULL_UC = {
    ("catalog", "main"): {"USE_CATALOG"},
    ("schema", "main.sales"): {"USE_SCHEMA"},
    ("table", "main.sales.orders"): {"SELECT"},
    ("table", "main.sales.customers"): {"SELECT"},
    ("table", "main.sales.revenue"): {"SELECT"},
    ("catalog", "ref"): {"USE_CATALOG"},
    ("schema", "ref.shared"): {"USE_SCHEMA"},
    ("function", "ref.shared.fiscal_quarter"): {"EXECUTE"},
}


def space(
    *permissions: GeniePermission, warehouse: str = "w1", body: dict[str, Any] | None = None
) -> GenieSpaceResource:
    return GenieSpaceResource(
        key="sales",
        title="Sales",
        warehouse_id=warehouse,
        serialized_space=serialize(body or BODY),
        permissions=permissions,
    )


class FakeGrants:
    """Answers from per-principal maps and records every read; a securable in ``denied`` reads as ``None``."""

    def __init__(
        self,
        uc: dict[str, dict[tuple[str, str], set[str]]],
        warehouse: dict[str, set[str]] | None = None,
        denied: set[str] | None = None,
    ) -> None:
        self.uc = uc
        self.warehouse = warehouse or {}
        self.denied = denied or set()
        self.reads: list[tuple[str, str, str]] = []

    def privileges(self, securable_type: str, name: str, principal: str) -> frozenset[str] | None:
        self.reads.append((securable_type, name, principal))
        if name in self.denied:
            return None
        return frozenset(self.uc.get(principal, {}).get((securable_type, name), set()))

    def warehouse_levels(self, warehouse_id: str, principal: str, identity: str) -> frozenset[str] | None:
        self.reads.append(("warehouse", warehouse_id, f"{identity}:{principal}"))
        if warehouse_id in self.denied:
            return None
        return frozenset(self.warehouse.get(principal, set()))


def complete(*principals: str) -> FakeGrants:
    return FakeGrants({name: {key: set(value) for key, value in FULL_UC.items()} for name in principals})


def test_a_consumer_missing_select_on_one_source_yields_one_finding() -> None:
    fake = complete("analysts")
    fake.uc["analysts"][("table", "main.sales.customers")] = set()
    fake.warehouse["analysts"] = {"CAN_USE"}
    [check] = grants_check.check_grants([space(ANALYSTS)], fake)
    assert [item.to_dict() for item in check.findings] == [
        {
            "code": "genie-grant-select",
            "identity": "group",
            "principal": "analysts",
            "privilege": "SELECT",
            "securable": "main.sales.customers",
            "securable_type": "table",
            "space": "sales",
        }
    ]
    assert "genie-grant-select: group analysts lacks SELECT on table main.sales.customers" in check.text()


def test_every_missing_grant_has_its_own_code() -> None:
    [check] = grants_check.check_grants([space(ANALYSTS)], FakeGrants({}))
    assert {item.code for item in check.findings} == {
        "genie-grant-use-catalog",
        "genie-grant-use-schema",
        "genie-grant-select",
        "genie-grant-execute",
        "genie-grant-warehouse",
    }
    assert len(check.findings) == 2 + 2 + 3 + 1 + 1


def test_complete_grants_and_all_privileges_pass() -> None:
    fake = complete("analysts")
    fake.uc["analysts"][("table", "main.sales.orders")] = {"ALL_PRIVILEGES"}
    fake.warehouse["analysts"] = {"CAN_MONITOR"}
    [check] = grants_check.check_grants([space(ANALYSTS)], fake)
    assert check.findings == ()
    assert check.text().startswith("genie_space sales ('Sales'): ok")


def test_only_consumers_are_checked() -> None:
    fake = FakeGrants({})
    [check] = grants_check.check_grants([space(VIEWER)], fake)
    assert fake.reads == []
    assert check.findings == ()
    assert "no consumer declared" in check.text()


def test_each_principal_and_securable_is_asked_once() -> None:
    fake = complete("analysts")
    fake.warehouse["analysts"] = {"CAN_USE"}
    grants_check.check_grants([space(ANALYSTS), space(ANALYSTS)], fake)
    assert len(fake.reads) == len(set(fake.reads)) == len(FULL_UC) + 1


def test_variables_and_unreadable_grants_are_unchecked_never_missing() -> None:
    fake = complete("analysts")
    fake.denied = {"main.sales.orders"}
    [check] = grants_check.check_grants([space(ANALYSTS, warehouse="${var.warehouse_id}")], fake)
    assert check.findings == ()
    assert {(item.securable, item.reason) for item in check.unchecked} == {
        ("main.sales.orders", "grants not readable"),
        ("${var.warehouse_id}", "bundle variable"),
    }


def test_principals_carry_identity_and_api_caller() -> None:
    fake = complete(REPORTER.principal)
    fake.warehouse[REPORTER.principal] = {"CAN_USE"}
    [check] = grants_check.check_grants([space(REPORTER, VIEWER)], fake)
    principals = check.to_dict()["principals"]
    assert principals == [
        {
            "api_caller": True,
            "consumer": True,
            "identity": "service_principal",
            "level": "CAN_RUN",
            "principal": REPORTER.principal,
        },
        {
            "api_caller": False,
            "consumer": False,
            "identity": "user",
            "level": "CAN_VIEW",
            "principal": "viewer@example.com",
        },
    ]
    assert ("warehouse", "w1", f"service_principal:{REPORTER.principal}") in fake.reads
    json.dumps(check.to_dict())


class PermissionDenied(Exception):  # noqa: N818 - named like the SDK error the adapter recognizes
    pass


class _Page:
    def __init__(self, assignments: list[dict[str, Any]], token: str | None = None) -> None:
        self.privilege_assignments = assignments
        self.next_page_token = token


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.grants = self
        self.permissions = self

    def get_effective(self, **kwargs: Any) -> _Page:  # noqa: ANN401
        self.calls.append(kwargs)
        if kwargs["full_name"] == "secret.s.t":
            raise PermissionDenied
        if kwargs["full_name"] == "broken.s.t":
            raise RuntimeError
        if kwargs["page_token"] is None:
            return _Page([{"principal": "analysts", "privileges": [{"privilege": "SELECT"}]}], "next")
        return _Page([{"principal": "all", "privileges": [{"privilege": "USE_SCHEMA"}]}])

    def get(self, request_object_type: str, request_object_id: str) -> dict[str, Any]:
        assert request_object_type == "warehouses"
        if request_object_id == "secret":
            raise PermissionDenied
        return {
            "access_control_list": [
                {"group_name": "users", "all_permissions": [{"permission_level": "CAN_USE"}]},
                {"user_name": "a@example.com", "all_permissions": [{"permission_level": "CAN_MANAGE"}]},
                {
                    "service_principal_name": "sp-1",
                    "all_permissions": [{"permission_level": "CAN_VIEW"}],
                },
            ]
        }


def test_sdk_adapter_reads_every_page_of_effective_privileges() -> None:
    client = FakeClient()
    found = grants_check.SdkGrants(client).privileges("table", "main.sales.orders", "analysts")
    assert found == {"SELECT", "USE_SCHEMA"}
    assert [call["page_token"] for call in client.calls] == [None, "next"]
    assert client.calls[0]["principal"] == "analysts"
    assert client.calls[0]["max_results"] == 0


def test_sdk_adapter_maps_permission_denied_to_none_and_raises_the_rest() -> None:
    adapter = grants_check.SdkGrants(FakeClient())
    assert adapter.privileges("table", "secret.s.t", "analysts") is None
    assert adapter.warehouse_levels("secret", "analysts", "group") is None
    with pytest.raises(RuntimeError):
        adapter.privileges("table", "broken.s.t", "analysts")


def test_sdk_adapter_counts_the_users_group_for_users_and_groups_only() -> None:
    adapter = grants_check.SdkGrants(FakeClient())
    assert adapter.warehouse_levels("w1", "a@example.com", "user") == {"CAN_USE", "CAN_MANAGE"}
    assert adapter.warehouse_levels("w1", "analysts", "group") == {"CAN_USE"}
    assert adapter.warehouse_levels("w1", "sp-1", "service_principal") == {"CAN_VIEW"}


SPACES = """
from bricksmith.dab.genie import GeniePermission, GenieSpaceSpec, TableSource

SALES = GenieSpaceSpec(
    key="sales",
    title="Sales questions",
    warehouse_id="w1",
    sources=(TableSource(task="main.sales.orders"),),
    permissions=(
        GeniePermission("CAN_RUN", group="analysts"),
        GeniePermission("CAN_MANAGE", user="owner@example.com"),
        GeniePermission("CAN_RUN", service_principal="sp-1", api_caller=True),
    ),
)
"""

TASK = """
from bricksmith.tasks import Task
class Orders(Task):
    outputs = "orders"
    def run(self, ctx): ...
"""


@pytest.fixture
def genie_grants_declared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    for relative, text in {"catalogs/main/sales/orders.py": TASK, "genie/spaces.py": SPACES}.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    toml = '[tasks]\nroot = "catalogs"\n[bundle]\ngenie_spaces = ["genie/spaces.py"]\n'
    toml += '[mappings.catalogs]\nmain = "dev_main"\n'
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return tmp_path


def run_cli(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fake: FakeGrants, *flags: str
) -> tuple[int, str]:
    monkeypatch.setattr(grants_check, "connect", lambda context: fake)  # noqa: ARG005
    code = main(["--profile", "p", "bundle", "genie-grants", "--project", str(root), *flags])
    return code, capsys.readouterr().out


def granted(*principals: str) -> FakeGrants:
    uc = {("catalog", "dev_main"): {"USE_CATALOG"}, ("schema", "dev_main.sales"): {"USE_SCHEMA"}}
    uc[("table", "dev_main.sales.orders")] = {"SELECT"}
    return FakeGrants(
        {name: {key: set(value) for key, value in uc.items()} for name in principals},
        {name: {"CAN_USE"} for name in principals},
    )


def test_cli_reports_a_missing_grant_and_exits_4(
    genie_grants_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = granted("analysts", "owner@example.com", "sp-1")
    fake.uc["analysts"][("table", "dev_main.sales.orders")] = set()
    code, out = run_cli(genie_grants_declared, monkeypatch, capsys, fake, "--json")
    assert code == 4
    [found] = json.loads(out)["spaces"]
    assert [(item["code"], item["principal"], item["securable"]) for item in found["findings"]] == [
        ("genie-grant-select", "analysts", "dev_main.sales.orders")
    ]
    assert {item["principal"]: item["api_caller"] for item in found["principals"]} == {
        "analysts": False,
        "owner@example.com": False,
        "sp-1": True,
    }
    assert {item["identity"] for item in found["principals"]} == {"group", "user", "service_principal"}


def test_cli_text_passes_when_every_consumer_holds_the_grants(
    genie_grants_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = run_cli(genie_grants_declared, monkeypatch, capsys, granted("analysts", "owner@example.com", "sp-1"))
    assert code == 0
    assert "service_principal sp-1: CAN_RUN, api caller" in out
    assert out.rstrip().endswith("ok: every consumer holds the grants")


def test_cli_without_spaces_needs_no_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "catalogs").mkdir()
    (tmp_path / "bricksmith.toml").write_text('[tasks]\nroot = "catalogs"\n', encoding="utf-8")
    monkeypatch.setattr(grants_check, "connect", lambda context: pytest.fail("no workspace"))  # noqa: ARG005
    assert main(["--profile", "p", "bundle", "genie-grants", "--project", str(tmp_path)]) == 0
    assert "nothing to check" in capsys.readouterr().out

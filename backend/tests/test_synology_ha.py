"""Synology High Availability (SHA): detection, shutdown order, dry run.

Every DSM call is mocked; nothing here talks to a real NAS.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

import app.adapters.synology as synology
import app.engine.executor as executor
from app.adapters.synology import SynologyAdapter, ha_payload_says_standalone, ha_role_and_state
from app.engine.executor import ActionError, execute_action, synology_shutdown_plan
from app.models import Host
from app.security import encrypt_json

AUTH_OK = {"success": True, "data": {"sid": "sid-123"}}
NO_API = {"success": False, "error": {"code": 102}}
HA_APIS = ("SYNO.Core.HA", "SYNO.HA.Cluster", "SYNO.SHA.Cluster")


def fake_dsm(monkeypatch: pytest.MonkeyPatch, answers: dict[tuple[str, str], Any]) -> list[tuple[str, str]]:
    """Patch SynologyAdapter._get with canned DSM answers keyed by (api, method)."""
    calls: list[tuple[str, str]] = []

    async def _get(self: SynologyAdapter, path: str, params: dict[str, Any]) -> dict[str, Any]:
        key = (str(params.get("api")), str(params.get("method")))
        calls.append(key)
        if key[0] == "SYNO.API.Auth":
            return AUTH_OK
        answer = answers.get(key, NO_API)
        if isinstance(answer, Exception):
            raise answer
        if answer.get("success") is False:
            raise RuntimeError(f"Synology API error: {answer.get('error')}")
        return answer

    monkeypatch.setattr(SynologyAdapter, "_get", _get)
    return calls


# --- detection --------------------------------------------------------------


async def test_ha_active_node(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(
        monkeypatch,
        {("SYNO.Core.HA", "get"): {"success": True, "data": {"enabled": True, "role": "active", "status": "normal"}}},
    )
    info = await SynologyAdapter("192.0.2.20").ha_info()
    assert info["ha"] is True
    assert info["role"] == "active"
    assert info["state"] == "normal"


async def test_ha_passive_node(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(
        monkeypatch,
        {("SYNO.HA.Cluster", "get"): {"success": True, "data": {"local_role": "Passive", "cluster_status": "Normal"}}},
    )
    info = await SynologyAdapter("192.0.2.21").ha_info()
    assert info["ha"] is True
    assert info["api"] == "SYNO.HA.Cluster"
    assert info["role"] == "passive"


async def test_ha_split_brain(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(
        monkeypatch,
        {("SYNO.Core.HA", "status"): {"success": True, "data": {"role": "active", "status": "split-brain"}}},
    )
    info = await SynologyAdapter("192.0.2.20").ha_info()
    assert info["ha"] is True
    assert info["state"] == "split_brain"


async def test_ha_degraded(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(
        monkeypatch,
        {("SYNO.SHA.Cluster", "get"): {"success": True, "data": {"role": "active", "status": "degraded"}}},
    )
    info = await SynologyAdapter("192.0.2.20").ha_info()
    assert info["ha"] is True
    assert info["state"] == "degraded"


async def test_single_box_is_not_ha(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_dsm(monkeypatch, {})  # every HA API answers "API does not exist"
    info = await SynologyAdapter("192.0.2.30").ha_info()
    assert info == {"ha": False}
    assert {api for api, _ in calls if api != "SYNO.API.Auth"} == set(HA_APIS)


async def test_ha_package_installed_but_not_configured_is_not_ha(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(monkeypatch, {("SYNO.Core.HA", "get"): {"success": True, "data": {"enabled": False}}})
    info = await SynologyAdapter("192.0.2.30").ha_info()
    assert info["ha"] is False


def test_payload_helpers() -> None:
    assert ha_payload_says_standalone({"status": "standalone"})
    assert ha_payload_says_standalone({"is_ha": False})
    assert not ha_payload_says_standalone({"role": "active", "status": "normal"})
    assert ha_role_and_state({"split_brain": True})["state"] == "split_brain"
    assert ha_role_and_state({"server_role": "ACTIVE"})["role"] == "active"


async def test_bare_failure_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """success=false without an error object must not read as success."""
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": False})

    monkeypatch.setattr(
        synology.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), timeout=kw.get("timeout"))
    )
    with pytest.raises(RuntimeError, match="Synology API error"):
        await SynologyAdapter("192.0.2.20", use_https=False)._get("/webapi/entry.cgi", {"api": "x"})


# --- adapter cluster shutdown ------------------------------------------------


async def test_cluster_shutdown_uses_ha_api(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_dsm(monkeypatch, {("SYNO.HA.Cluster", "shutdown"): {"success": True}})
    out = await SynologyAdapter("192.0.2.20").shutdown_cluster()
    assert out["api"] == "SYNO.HA.Cluster"
    assert ("SYNO.Core.System", "shutdown") not in calls


async def test_cluster_shutdown_without_fallback_never_shuts_active_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_dsm(monkeypatch, {("SYNO.Core.System", "shutdown"): {"success": True}})
    with pytest.raises(RuntimeError):
        await SynologyAdapter("192.0.2.20").shutdown_cluster(fallback_standalone=False)
    assert ("SYNO.Core.System", "shutdown") not in calls


async def test_cluster_shutdown_default_keeps_standalone_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dsm(monkeypatch, {("SYNO.Core.System", "shutdown"): {"success": True}})
    out = await SynologyAdapter("192.0.2.20").shutdown_cluster()
    assert out["api"] == "SYNO.Core.System"


# --- executor: order, failures, dry run --------------------------------------


class FakeSyn:
    timeout = 20.0

    def __init__(
        self,
        log: list[tuple[str, str]],
        address: str,
        fail: set[str],
        ha: dict[str, Any] | None = None,
    ) -> None:
        self.log, self.address, self.fail, self.ha = log, address, fail, ha

    async def ha_info(self) -> dict[str, Any]:
        # Read-only status call: kept out of the shutdown log on purpose.
        if self.ha is None:
            raise RuntimeError("HA status unavailable")
        answer = self.ha.get(self.address, {"ha": False})
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def shutdown_cluster(self, fallback_standalone: bool = True) -> dict[str, Any]:
        assert fallback_standalone is False, "executor must not let the adapter shut the active node alone"
        self.log.append(("cluster", self.address))
        if "cluster" in self.fail:
            raise RuntimeError("no HA shutdown method succeeded")
        return {"ok": True, "api": "SYNO.HA.Cluster"}

    async def shutdown(self) -> dict[str, Any]:
        self.log.append(("shutdown", self.address))
        if self.address in self.fail:
            raise RuntimeError("unreachable")
        return {"success": True}


def patch_synology(
    monkeypatch: pytest.MonkeyPatch, fail: set[str] | None = None, ha: dict[str, Any] | None = None
) -> list[tuple[str, str]]:
    log: list[tuple[str, str]] = []

    def factory(host: Host, address: str | None = None) -> FakeSyn:
        return FakeSyn(log, address or host.address, fail or set(), ha)

    monkeypatch.setattr(executor, "synology_from", factory)
    return log


def nas(extra: dict[str, Any]) -> Host:
    return Host(name="NAS", kind="synology", address="192.0.2.20", port=5001, extra_json=json.dumps(extra))


async def run(host: Host, atype: str = "synology_shutdown", **kw: Any) -> dict[str, Any]:
    opts = {"dry_run": False, "live": True, "protect_critical": False, **kw}
    return await execute_action(None, {"type": atype}, target=None, host=host, **opts)  # type: ignore[arg-type]


async def test_ha_cluster_api_first_then_passive_never_active_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    out = await run(nas({"ha": True, "passive_address": "192.0.2.22"}))
    assert log == [("cluster", "192.0.2.20"), ("shutdown", "192.0.2.22")]
    assert out["ha"] is True


async def test_ha_without_cluster_api_shuts_passive_before_active(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch, fail={"cluster"})
    await run(nas({"ha": True, "passive_address": "192.0.2.22", "node_a": "192.0.2.21"}))
    assert log == [
        ("cluster", "192.0.2.20"),
        ("shutdown", "192.0.2.22"),
        ("shutdown", "192.0.2.21"),
        ("shutdown", "192.0.2.20"),
    ]


async def test_ha_shutdown_fails_loudly_when_nothing_shut_down(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_synology(monkeypatch, fail={"cluster", "192.0.2.20", "192.0.2.22"})
    with pytest.raises(ActionError, match="every node"):
        await run(nas({"ha": True, "passive_address": "192.0.2.22"}))


async def test_explicit_ha_action_on_unflagged_host(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    await run(nas({}), atype="synology_ha_shutdown")
    assert log[0] == ("cluster", "192.0.2.20")


async def test_single_box_plain_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    out = await run(nas({"mac": "00:11:32:00:00:01"}))
    assert log == [("shutdown", "192.0.2.20")]
    assert "ha" not in out


async def test_dry_run_shows_ha_plan_and_touches_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    out = await run(nas({"ha": True, "passive_address": "192.0.2.22"}), dry_run=True)
    assert log == []
    assert out["dry_run"] is True
    steps = [s["step"] for s in out["plan"]["steps"]]
    assert steps == ["ha_cluster_api", "passive_node_shutdown", "active_shutdown_if_cluster_api_failed"]


async def test_live_actions_off_touches_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch)
    out = await run(nas({"ha": True, "passive_address": "192.0.2.22"}), live=False)
    assert log == []
    assert out["live_disabled"] is True


def test_plan_warns_without_passive_address() -> None:
    plan = synology_shutdown_plan(nas({"ha": True}), None, "synology_shutdown")
    assert plan["ha"] is True
    assert "passive" in plan["warning"]
    only_active = synology_shutdown_plan(nas({"ha": True, "node_a": "192.0.2.21"}), None, "synology_shutdown")
    assert "warning" in only_active
    # As the Inventory form saves it: node_a = active node IP, node_b = passive node IP.
    ui = synology_shutdown_plan(nas({"ha": True, "node_a": "192.0.2.21", "node_b": "192.0.2.22"}), None, "x")
    assert [s["address"] for s in ui["steps"] if s["step"] == "passive_node_shutdown"] == ["192.0.2.22", "192.0.2.21"]
    assert "warning" not in ui


async def test_restore_wakes_both_ha_nodes_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    host = nas({"ha": True, "mac": "00:11:32:00:00:01", "mac_passive": "00:11:32:00:00:02"})
    out = await run(host, atype="wol", dry_run=True)
    assert out["macs"] == ["00:11:32:00:00:01", "00:11:32:00:00:02"]


# --- live role, split-brain / degraded ----------------------------------------

CLUSTER = "192.0.2.20"
NODE_1 = "192.0.2.21"
NODE_2 = "192.0.2.22"
SAVED = {"ha": True, "node_a": NODE_1, "node_b": NODE_2}  # node_a saved as active, node_b as passive


def ha_answer(role: str | None, state: str = "normal") -> dict[str, Any]:
    out: dict[str, Any] = {"ha": True, "api": "SYNO.Core.HA", "state": state}
    if role:
        out["role"] = role
    return out


def sent_notices(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    async def fake_send(session: Any, message: str, title: str = "", channel_id: Any = None) -> dict[str, Any]:
        sent.append(message)
        return {"sent": 1}

    monkeypatch.setattr(executor, "send_to_channels", fake_send)
    return sent


async def test_live_role_orders_fallback_by_live_role(monkeypatch: pytest.MonkeyPatch) -> None:
    # Same as saved: node_a active, node_b passive.
    log = patch_synology(
        monkeypatch,
        fail={"cluster"},
        ha={CLUSTER: ha_answer("active"), NODE_1: ha_answer("active"), NODE_2: ha_answer("passive")},
    )
    out = await run(nas(SAVED))
    assert [e for e in log if e[0] == "shutdown"] == [("shutdown", NODE_2), ("shutdown", NODE_1), ("shutdown", CLUSTER)]
    assert out["role_source"] == "live"


async def test_roles_swapped_since_saved_follow_the_live_role(monkeypatch: pytest.MonkeyPatch) -> None:
    # The saved config says node_a is active, but a failover happened: node_a is passive now.
    log = patch_synology(
        monkeypatch,
        fail={"cluster"},
        ha={CLUSTER: ha_answer("active"), NODE_1: ha_answer("passive"), NODE_2: ha_answer("active")},
    )
    out = await run(nas(SAVED))
    assert [e for e in log if e[0] == "shutdown"] == [("shutdown", NODE_1), ("shutdown", NODE_2), ("shutdown", CLUSTER)]
    assert out["role_source"] == "live"
    assert "swapped" in out["warning"]


async def test_unknown_live_role_falls_back_to_saved_order_with_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # One node does not answer, so the roles cannot be trusted.
    log = patch_synology(
        monkeypatch,
        fail={"cluster"},
        ha={CLUSTER: ha_answer("active"), NODE_1: RuntimeError("timeout"), NODE_2: ha_answer("active")},
    )
    with caplog.at_level("WARNING"):
        out = await run(nas(SAVED))
    assert [e for e in log if e[0] == "shutdown"] == [("shutdown", NODE_2), ("shutdown", NODE_1), ("shutdown", CLUSTER)]
    assert out["role_source"] == "saved"
    assert "Could not read the live HA role" in out["warning"]
    assert "saved node order" in caplog.text


async def test_role_check_that_errors_entirely_uses_saved_order(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch_synology(monkeypatch, fail={"cluster"}, ha=None)
    out = await run(nas(SAVED))
    assert [e for e in log if e[0] == "shutdown"] == [("shutdown", NODE_2), ("shutdown", NODE_1), ("shutdown", CLUSTER)]
    assert out["role_source"] == "saved"


async def test_split_brain_shuts_down_normally_and_notifies(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = sent_notices(monkeypatch)
    log = patch_synology(
        monkeypatch,
        ha={
            CLUSTER: ha_answer("active", "split_brain"),
            NODE_1: ha_answer("active", "split_brain"),
            NODE_2: ha_answer("active", "split_brain"),
        },
    )
    out = await run(nas(SAVED))
    assert log[0] == ("cluster", CLUSTER)  # the normal shutdown still runs
    assert len(sent) == 1 and "split-brain" in sent[0]
    assert out["cluster_state"] == "split_brain"


async def test_degraded_shuts_down_normally_and_notifies(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = sent_notices(monkeypatch)
    log = patch_synology(
        monkeypatch,
        ha={CLUSTER: ha_answer("active", "degraded"), NODE_1: ha_answer("active", "degraded"), NODE_2: {"ha": False}},
    )
    await run(nas(SAVED))
    assert log[0] == ("cluster", CLUSTER)
    assert len(sent) == 1 and "degraded" in sent[0]


async def test_healthy_cluster_sends_no_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = sent_notices(monkeypatch)
    patch_synology(
        monkeypatch,
        ha={CLUSTER: ha_answer("active"), NODE_1: ha_answer("active"), NODE_2: ha_answer("passive")},
    )
    await run(nas(SAVED))
    assert sent == []


async def test_failed_notice_does_not_stop_the_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*a: Any, **k: Any) -> Any:
        raise ActionError("No notification channels are turned on.")

    monkeypatch.setattr(executor, "send_to_channels", broken)
    log = patch_synology(monkeypatch, ha={CLUSTER: ha_answer("active", "degraded"), NODE_1: ha_answer("active")})
    out = await run(nas(SAVED))
    assert ("cluster", CLUSTER) in log
    assert any("notify_failed" in n for n in out["steps"] if isinstance(n, dict))


async def test_dry_run_shows_live_role_and_notice_without_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = sent_notices(monkeypatch)
    log = patch_synology(
        monkeypatch,
        ha={
            CLUSTER: ha_answer("active", "split_brain"),
            NODE_1: ha_answer("passive", "split_brain"),
            NODE_2: ha_answer("active", "split_brain"),
        },
    )
    host = nas(SAVED)
    host.credentials_enc = encrypt_json({"username": "u", "password": "p"})
    out = await run(host, dry_run=True)
    plan = out["plan"]
    assert log == [] and sent == []  # nothing shut down, nothing sent
    assert plan["role_source"] == "live"
    assert plan["roles"] == {NODE_1: "passive", NODE_2: "active"}
    assert plan["cluster_state"] == "split_brain"
    assert "split-brain" in plan["notify"]
    assert [s["step"] for s in plan["steps"]] == [
        "ha_cluster_api",
        "passive_node_shutdown",
        "active_node_shutdown",
        "active_shutdown_if_cluster_api_failed",
    ]
    assert plan["steps"][1]["address"] == NODE_1


async def test_dry_run_without_credentials_skips_the_role_check(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_synology(monkeypatch, ha={CLUSTER: ha_answer("active")})
    out = await run(nas(SAVED), dry_run=True)
    assert "role_check" in out
    assert out["plan"]["role_source"] == "saved"


def test_plan_without_probe_keeps_saved_order() -> None:
    plan = synology_shutdown_plan(nas(SAVED), None, "synology_shutdown")
    assert plan["role_source"] == "saved"
    assert [s["address"] for s in plan["steps"] if s["step"] == "passive_node_shutdown"] == [NODE_2, NODE_1]
    assert "notify" not in plan

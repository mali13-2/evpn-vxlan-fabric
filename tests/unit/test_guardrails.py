"""Offline tests: the guardrails must block every unsafe change and allow safe ones."""
import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "fabric"))
from generate import load_intent  # noqa: E402
from netops.guardrails import check  # noqa: E402

INTENT = load_intent(ROOT / "fabric" / "intent.yml")
CUR = INTENT["tenants"]
LEAVES = INTENT["leaves"]


def rules(proposed):
    return {r for r, _ in check(CUR, proposed, LEAVES)}


def test_safe_new_tenant_is_allowed():
    p = copy.deepcopy(CUR) + [{"name": "storage", "vni": 10300, "hosts": [
        {"name": "st1", "leaf": "leaf2", "ip": "192.168.30.1/24"},
        {"name": "st2", "leaf": "leaf3", "ip": "192.168.30.2/24"}]}]
    assert rules(p) == set()


def test_deleting_a_tenant_is_blocked():
    assert "R2-protected" in rules(copy.deepcopy(CUR[:1]))


def test_moving_a_host_between_tenants_is_blocked():
    p = copy.deepcopy(CUR)
    host = p[0]["hosts"].pop()
    p[1]["hosts"].append(host)
    assert "R2-protected" in rules(p)


def test_reusing_a_vni_is_blocked():
    p = copy.deepcopy(CUR) + [{"name": "backup", "vni": CUR[0]["vni"],
                               "hosts": [{"name": "b1", "leaf": "leaf2", "ip": "10.5.0.1/24"}]}]
    assert "R3-isolation" in rules(p)


def test_unknown_leaf_and_port_exhaustion_are_blocked():
    p = copy.deepcopy(CUR) + [{"name": "batch", "vni": 10400, "hosts": [
        {"name": f"b{i}", "leaf": "leaf1", "ip": f"10.6.0.{i}/24"} for i in range(1, 7)]}]
    assert "R5-topology" in rules(p)
    p2 = copy.deepcopy(CUR) + [{"name": "edge", "vni": 10500,
                                "hosts": [{"name": "e1", "leaf": "leaf9", "ip": "10.7.0.1/24"}]}]
    assert "R5-topology" in rules(p2)


def test_vni_outside_policy_range_is_blocked():
    p = copy.deepcopy(CUR) + [{"name": "x", "vni": 5, "hosts": [
        {"name": "x1", "leaf": "leaf2", "ip": "10.8.0.1/24"}]}]
    assert "R4-vni-range" in rules(p)


def test_garbage_is_rejected():
    assert "R1-schema" in rules("not a list")

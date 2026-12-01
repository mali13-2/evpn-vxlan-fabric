"""Offline tests: run anywhere (CI included), no lab needed."""
import copy
import ipaddress
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "fabric"))
from generate import build_model, load_intent, render  # noqa: E402

INTENT = load_intent(ROOT / "fabric" / "intent.yml")
NODES, CABLES, HOSTS = build_model(INTENT)


def test_every_leaf_connects_to_every_spine():
    for n in NODES:
        if n["role"] == "leaf":
            assert {l["peer"] for l in n["links"]} == set(INTENT["spines"])


def test_point_to_point_links_are_valid_31s():
    for n in NODES:
        for l in n["links"]:
            a = ipaddress.ip_interface(f"{l['ip']}/31").network
            b = ipaddress.ip_interface(f"{l['peer_ip']}/31").network
            assert a == b, f"{n['name']} {l['ifname']}: ends are in different /31s"


def test_all_addresses_unique():
    ips = [l["ip"] for n in NODES for l in n["links"]] + [n["loopback"] for n in NODES]
    assert len(ips) == len(set(ips))


def test_bgp_peering_is_symmetric():
    by = {n["name"]: n for n in NODES}
    for n in NODES:
        for l in n["links"]:
            back = [x for x in by[l["peer"]]["links"] if x["peer"] == n["name"]][0]
            assert back["peer_ip"] == l["ip"] and back["peer_asn"] == n["asn"]


def test_leaves_get_vnis_only_for_their_tenants():
    for n in NODES:
        expected = {t["vni"] for t in INTENT["tenants"] for h in t["hosts"] if h["leaf"] == n["name"]}
        assert {v["vni"] for v in n["vnis"]} == expected


def test_render_writes_all_files(tmp_path):
    topo = render(INTENT, tmp_path)
    assert topo.exists()
    for n in NODES:
        assert (tmp_path / n["name"] / "frr.conf").exists()


def test_generator_rejects_duplicate_vni(tmp_path):
    bad = copy.deepcopy(INTENT)
    bad["tenants"][1]["vni"] = bad["tenants"][0]["vni"]
    f = tmp_path / "bad.yml"
    import yaml
    f.write_text(yaml.safe_dump(bad))
    with pytest.raises(SystemExit):
        load_intent(f)

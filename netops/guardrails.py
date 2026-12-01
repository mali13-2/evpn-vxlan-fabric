"""Safety guardrails for AI-proposed network changes (policy-as-code).

An LLM may only propose a new list of tenants. Before anything is built, the
proposal must pass every rule below. Each rule returns a list of violations;
an empty list means the change is allowed to go on to the digital-twin test.
"""
import ipaddress

VNI_MIN, VNI_MAX = 10000, 19999      # VNI range reserved for tenants by policy
MAX_HOSTS_PER_LEAF = 4                # access ports available per leaf


def check(current, proposed, leaves):
    """Compare the current tenants with the proposed ones; return [(rule, message), ...]."""
    v = []
    # R1 - schema: every field present and well-formed
    if not isinstance(proposed, list) or not proposed:
        return [("R1-schema", "proposal must be a non-empty list of tenants")]
    for t in proposed:
        if not isinstance(t, dict) or not {"name", "vni", "hosts"} <= set(t):
            return [("R1-schema", f"tenant entry is missing name/vni/hosts: {t}")]
        if not isinstance(t["vni"], int):
            return [("R1-schema", f"tenant {t['name']}: VNI must be an integer")]
        for h in t["hosts"]:
            if not isinstance(h, dict) or not {"name", "leaf", "ip"} <= set(h):
                return [("R1-schema", f"tenant {t['name']}: host entry is missing name/leaf/ip: {h}")]
            try:
                ipaddress.ip_interface(h["ip"])
            except ValueError:
                v.append(("R1-schema", f"host {h['name']}: invalid IP {h['ip']}"))

    # R2 - existing tenants are protected: nothing removed, moved or renumbered
    by_name = {t["name"]: t for t in proposed}
    for old in current:
        new = by_name.get(old["name"])
        if new is None:
            v.append(("R2-protected", f"tenant {old['name']} would be deleted"))
            continue
        if new["vni"] != old["vni"]:
            v.append(("R2-protected", f"tenant {old['name']} VNI changed {old['vni']} -> {new['vni']}"))
        new_hosts = {h["name"]: h for h in new["hosts"]}
        for h in old["hosts"]:
            n = new_hosts.get(h["name"])
            if n is None:
                v.append(("R2-protected", f"host {h['name']} would be removed from tenant {old['name']}"))
            elif (n["leaf"], n["ip"]) != (h["leaf"], h["ip"]):
                v.append(("R2-protected", f"host {h['name']} would be moved or re-addressed"))

    # R3 - isolation: unique tenant names and VNIs, a host belongs to exactly one tenant
    names = [t["name"] for t in proposed]
    vnis = [t["vni"] for t in proposed]
    hosts = [h["name"] for t in proposed for h in t["hosts"]]
    for dup in {x for x in names if names.count(x) > 1}:
        v.append(("R3-isolation", f"tenant name {dup} used twice"))
    for dup in {x for x in vnis if vnis.count(x) > 1}:
        v.append(("R3-isolation", f"VNI {dup} shared by two tenants (would merge them)"))
    for dup in {x for x in hosts if hosts.count(x) > 1}:
        v.append(("R3-isolation", f"host {dup} placed in more than one tenant"))

    # R4 - VNI range
    for t in proposed:
        if not VNI_MIN <= t["vni"] <= VNI_MAX:
            v.append(("R4-vni-range", f"tenant {t['name']}: VNI {t['vni']} outside {VNI_MIN}-{VNI_MAX}"))

    # R5 - topology: hosts only on existing leaves, and leaf ports are limited
    per_leaf = {}
    for t in proposed:
        for h in t["hosts"]:
            if h["leaf"] not in leaves:
                v.append(("R5-topology", f"host {h['name']} on unknown leaf {h['leaf']}"))
            per_leaf[h["leaf"]] = per_leaf.get(h["leaf"], 0) + 1
    for leaf, n in per_leaf.items():
        if n > MAX_HOSTS_PER_LEAF:
            v.append(("R5-topology", f"{leaf} would need {n} host ports (max {MAX_HOSTS_PER_LEAF})"))

    # R6 - addressing: within a tenant, one subnet and unique addresses
    for t in proposed:
        try:
            ifs = [ipaddress.ip_interface(h["ip"]) for h in t["hosts"]]
        except ValueError:
            continue
        if len({i.network for i in ifs}) > 1:
            v.append(("R6-addressing", f"tenant {t['name']}: hosts are in different subnets"))
        ips = [i.ip for i in ifs]
        if len(set(ips)) != len(ips):
            v.append(("R6-addressing", f"tenant {t['name']}: duplicate IP address"))
    return v

"""Shared helpers: the fabric model (from intent.yml) and safe access to lab containers."""
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "fabric"))
from generate import build_model, load_intent  # noqa: E402

INTENT = load_intent(ROOT / "fabric" / "intent.yml")
NODES, CABLES, HOSTS = build_model(INTENT)
BY_NAME = {n["name"]: n for n in NODES}
LAB = INTENT["fabric"]["name"]
ROUTERS = [n["name"] for n in NODES]
SPINES = [n["name"] for n in NODES if n["role"] == "spine"]
LEAVES = [n["name"] for n in NODES if n["role"] == "leaf"]
RESULTS = ROOT / "results"
MODELS = ROOT / "models"

# Every leaf-spine cable, described from both ends
FABRIC_LINKS = []
for leaf in LEAVES:
    for l in BY_NAME[leaf]["links"]:
        spine_side = next(x for x in BY_NAME[l["peer"]]["links"] if x["peer"] == leaf)
        FABRIC_LINKS.append({
            "name": f"{leaf}-{l['peer']}",
            "leaf": leaf, "leaf_if": l["ifname"], "leaf_ip": l["ip"],
            "spine": l["peer"], "spine_if": spine_side["ifname"], "spine_ip": l["peer_ip"],
        })

# BGP/BFD peer IP -> peer name, per router
PEER_NAME = {n["name"]: {l["peer_ip"]: l["peer"] for l in n["links"]} for n in NODES}


def container(node):
    return f"clab-{LAB}-{node}"


def dexec(node, *cmd, check=True, timeout=20):
    return subprocess.run(["docker", "exec", container(node), *cmd],
                          capture_output=True, text=True, check=check, timeout=timeout)


def vtysh(node, *commands, check=True):
    args = []
    for c in commands:
        args += ["-c", c]
    return dexec(node, "vtysh", *args, check=check)


def vtysh_json(node, command):
    return json.loads(dexec(node, "vtysh", "-c", f"{command} json").stdout)


def healthy():
    """True when every BGP session (and every BFD session, if enabled) is up."""
    bfd = INTENT["fabric"].get("bfd", {}).get("enabled")
    for n in NODES:
        peers = vtysh_json(n["name"], "show bgp ipv4 unicast summary")["peers"]
        if sum(p.get("state") == "Established" for p in peers.values()) != len(n["links"]):
            return False
        if bfd:
            up = sum(p.get("status") == "up" for p in vtysh_json(n["name"], "show bfd peers"))
            if up != len(n["links"]):
                return False
    return True


def wait_healthy(timeout=120, settle=3):
    start = time.time()
    while time.time() - start < timeout:
        try:
            if healthy():
                time.sleep(settle)
                return time.time() - start
        except (json.JSONDecodeError, subprocess.SubprocessError):
            pass
        time.sleep(1)
    raise SystemExit("fabric did not recover in time - check it with: pytest -v")

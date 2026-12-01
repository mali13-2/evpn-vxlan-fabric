# AI-Assisted EVPN-VXLAN Data Center Fabric

![CI](https://github.com/mali13-2/evpn-vxlan-fabric/actions/workflows/ci.yml/badge.svg)

IT 475 / IT 377 individual project, Illinois State University: *VXLAN in modern cloud and AI data centers*.

A leaf-spine data center network built from code, verified automatically, measured
under failure, and operated with AI: an ML model that diagnoses failures, and an
LLM copilot whose changes must pass policy guardrails and a digital twin.

| Layer | What it does |
|---|---|
| Fabric | 2 spines, 4 leaves (FRRouting), eBGP underlay with ECMP, EVPN-VXLAN overlay, BFD |
| Tenants | `ai` (VNI 10100) and `web` (VNI 10200), same subnet on purpose, fully isolated |
| Intent as code | `fabric/intent.yml` -> `fabric/generate.py` -> every config + topology |
| Verification | 46 live tests (`tests/test_fabric.py`) + offline tests and CI (`tests/unit`) |
| Experiments | Failover: link vs. silent failure, BFD off vs. on; classic STP baseline |
| AIOps | Telemetry collector, chaos engine, ML failure detection + localization, live detector |
| LLM copilot | Plain-English change -> Gemini -> 6 policy guardrails -> digital twin -> apply |

## Run it (GitHub Codespaces)
```bash
pip install -r requirements.txt
python fabric/generate.py
sudo containerlab deploy -t fabric/build/dc1.clab.yml
pytest -v
```

## Experiments
```bash
python experiments/failover.py --runs 5            # link / silent failure, BFD off / on
sudo containerlab deploy -t labs/stp-baseline/stp.clab.yml
python experiments/stp_baseline.py --runs 3         # same cable cut on a classic STP network
python experiments/plot_failover.py && python experiments/plot_compare.py
python experiments/trace_failure.py --failure silent --bfd on   # millisecond timeline
```

## AI failure detection
```bash
python -m netops.chaos --episodes 40   # inject labeled failures while collecting telemetry
python -m netops.train                 # train + evaluate on held-out episodes
python -m netops.detect                # live detector
```

## LLM copilot with guardrails and digital twin
```bash
read -s GEMINI_API_KEY && export GEMINI_API_KEY
python -m netops.copilot "add a tenant called storage with hosts on leaf2 and leaf3"
python -m netops.copilot --benchmark   # 10 safe + unsafe requests, scored
```

## Lessons learned while validating the measurements
1. `docker pause` freezes processes but not kernel forwarding, so it simulates nothing.
2. A policy-routing blackhole blocked BGP but not BFD packets, so BFD looked useless.
3. ECMP hashes each flow separately: always find the path of the flow you measure.
4. Failure injection must be atomic: silencing interfaces one by one hid the outage.

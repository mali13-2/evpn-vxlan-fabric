#!/usr/bin/env bash
# Starts Prometheus (:9090) and Grafana (:3000) next to the lab.
cd "$(dirname "$0")"
docker rm -f fabric-prometheus fabric-grafana >/dev/null 2>&1
docker run -d --name fabric-prometheus --network host \
  -v "$PWD/prometheus.yml:/etc/prometheus/prometheus.yml:ro" \
  prom/prometheus:v2.53.0 --config.file=/etc/prometheus/prometheus.yml --storage.tsdb.retention.time=1d
docker run -d --name fabric-grafana --network host \
  -e GF_AUTH_ANONYMOUS_ENABLED=true -e GF_AUTH_ANONYMOUS_ORG_ROLE=Admin -e GF_AUTH_DISABLE_LOGIN_FORM=true \
  -e GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=/var/lib/grafana/dashboards/fabric.json \
  -v "$PWD/grafana/provisioning:/etc/grafana/provisioning:ro" \
  -v "$PWD/grafana/dashboards:/var/lib/grafana/dashboards:ro" \
  grafana/grafana:11.2.0
echo "Prometheus: http://localhost:9090   Grafana: http://localhost:3000 (open it from the PORTS tab)"

.PHONY: help test releases up down status rollout-good rollout-bad rollout-fix e2e \
        drill-bad-release drill-network-drop fault clear-faults triage flaky clear-net logs

DEVICE ?= device-1
PORT   ?= 8081
FAULT  ?= camera_unplugged

help:            ## list targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/'

test:            ## unit + integration tests (no Docker needed)
	python3 -m pytest -q

releases:        ## build release bundles 1.1.0 (good), 1.2.0 (bad), 1.3.0 (fix)
	for v in 1.1.0 1.2.0 1.3.0; do python3 -m edgefleet.build_release releases/specs/$$v.json --out artifacts; done

up: releases     ## start the lab fleet + monitoring
	docker compose up -d --build
	@echo "Grafana http://localhost:3000  Prometheus :9090  Alertmanager :9093"

down:            ## stop and delete the lab (device state is lost)
	docker compose down -v

status:          ## version / slot / health per device
	@chaos/fleet-status.sh

rollout-good:    ## roll out 1.1.0 through canary -> early -> broad
	docker compose run --rm controller --release releases/1.1.0.json --report reports/rollout-1.1.0.json

rollout-bad:     ## roll out 1.2.0 (broken driver): must halt at the canary
	docker compose run --rm controller --release releases/1.2.0.json --report reports/rollout-1.2.0.json || true

rollout-fix:     ## roll out 1.3.0, the fix
	docker compose run --rm controller --release releases/1.3.0.json --report reports/rollout-1.3.0.json

e2e:             ## the CI end-to-end check
	chaos/e2e.sh

drill-bad-release: rollout-good rollout-bad status  ## drill 01

drill-network-drop: ## drill 02: cut device-4's uplink in the middle of its download
	chaos/cut-during-download.sh device-4 8084 30 & \
	docker compose run --rm controller --release releases/1.3.0.json --report reports/drill-02.json; \
	wait

fault:           ## inject a fault: make fault PORT=8083 FAULT=camera_pipeline_crash
	curl -fsS -XPOST localhost:$(PORT)/fault -d '{"type":"$(FAULT)"}'; echo

clear-faults:    ## clear faults on all devices
	for p in 8081 8082 8083 8084 8085 8086; do curl -fsS -XPOST localhost:$$p/fault -d '{"type":"clear"}' >/dev/null; done

triage:          ## software or hardware? make triage PORT=8083
	python3 -m edgefleet.triage http://localhost:$(PORT)

flaky:           ## bad uplink on DEVICE: make flaky DEVICE=device-3
	chaos/netem.sh $(DEVICE) flaky

clear-net:       ## restore DEVICE's network
	chaos/netem.sh $(DEVICE) clear

logs:            ## follow agent + pager logs
	docker compose logs -f --tail 20 device-1 device-4 pager

# On Windows without `make`, use .\make <name> (make.cmd does the same things).
COMPOSE = docker compose
CLI = $(COMPOSE) exec -T aegis-api python -m aegis.cli

.PHONY: up down run status reset test demo chaos-rename chaos-type chaos-nulls chaos-duplicates
up:
	$(COMPOSE) up -d --build --wait --remove-orphans minio postgres aegis-api dagster-webserver
	$(COMPOSE) up -d --remove-orphans
down:
	$(COMPOSE) stop
run status reset:
	$(CLI) $@
chaos-rename chaos-type chaos-nulls chaos-duplicates:
	$(CLI) chaos $(@:chaos-%=%)
demo:
	$(CLI) demo rename
test:
	python -m pytest -n 4

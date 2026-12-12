# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

# Configures the shell for recipes to use bash, enabling bash commands and ensuring
# that recipes exit on any command failure (including within pipes).
SHELL = /usr/bin/env bash -o pipefail
.SHELLFLAGS = -ec

## Variables
UV ?= uv
PRECOMMIT ?= $(UV) run --no-project --with pre-commit pre-commit
PYTHON_DIR := python
OST_DIR := ost
ONTOLOGY_SCHEMA := ontology/ontology.json
MAPPING_SCHEMA := ontology/mapping.json
DEPENDENCIES ?= uv git
OPTIONAL_DEPENDENCIES := java

define check_deps
	@echo "--- Checking for requested dependencies ---"
	@for dependency in $(1); do \
		echo "Checking for $$dependency..."; \
		if command -v $$dependency >/dev/null 2>&1; then \
			echo "$$dependency is installed."; \
		else \
			echo "$$dependency is NOT installed."; \
			echo "--- ERROR: Dependency '$$dependency' is missing. Please install it to proceed. Exiting. ---"; \
			exit 1; \
		fi; \
	done
	@echo "--- All checks complete. ---"
endef

## Version information
SPEC_VERSION := $(shell sed -n 's/^version = "\(.*\)"/\1/p' $(PYTHON_DIR)/pyproject.toml)
GIT_COMMIT := $(shell git rev-parse HEAD 2>/dev/null || echo unknown)
UV_REQUIRED_VERSION := $(shell sed -n 's/^required-version = "\(.*\)"/\1/p' $(PYTHON_DIR)/pyproject.toml)
UV_VERSION := $(shell $(UV) --version 2>/dev/null | awk '{print $$2}')

##@ General

.PHONY: help
help: ## Display this help
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage:\n  make \033[36m<target>\033[0m\n"} /^[a-zA-Z_0-9\.-]+:.*?##/ { printf "  \033[36m%-40s\033[0m %s\n", $$1, $$2 } /^##@/ { printf "\n\033[1m%s\033[0m\n", substr($$0, 5) } ' $(MAKEFILE_LIST)

.PHONY: version
version: ## Display version information
	@echo "Ossie version: ${SPEC_VERSION}"
	@echo "Git commit: ${GIT_COMMIT}"
	@echo "uv required: ${UV_REQUIRED_VERSION}"
	@echo "uv installed: ${UV_VERSION}"

.PHONY: setup
setup: python-setup ## Set up the local development environment

.PHONY: clean
clean: python-clean ost-clean ## Remove caches, build artifacts, and virtual environments
	@echo "--- Removing root caches, virtual environment, and Python bytecode ---"
	@rm -rf .coverage .hypothesis .mypy_cache .pytest_cache .ruff_cache .venv
	@find python validation scripts compliance ost core-spec/grammar -type d \( -name "__pycache__" -o -name ".pytest_cache" -o -name ".mypy_cache" -o -name ".ruff_cache" \) -prune -exec rm -rf {} +
	@echo "--- Cleanup complete ---"

.PHONY: test
test: test-validation test-python test-scripts test-examples compliance-test ## Run core and executable example test suites

.PHONY: check
check: test validate spec-check compliance-validate ## Run tests, validation, and generated-spec checks

##@ Validation

.PHONY: validate
validate: DEPENDENCIES := $(UV)
validate: ## Validate all canonical example documents
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Validating canonical examples ---"
	@$(UV) run --no-project validation/validate.py examples/tpcds_semantic_model.yaml
	@$(UV) run --no-project validation/validate.py examples/renamed_fields.yaml
	@$(UV) run --no-project validation/validate.py examples/minimal.yaml examples/minimal.json
	@$(UV) run --no-project validation/validate.py examples/foaf_owl_import.yaml --schema $(ONTOLOGY_SCHEMA)
	@$(UV) run --no-project validation/validate.py examples/flights.yaml --schema $(ONTOLOGY_SCHEMA)
	@$(UV) run --no-project validation/validate.py examples/flights.ontology.yaml --schema $(ONTOLOGY_SCHEMA)
	@$(UV) run --no-project validation/validate.py examples/flights.semantic_model.yaml
	@$(UV) run --no-project validation/validate.py examples/flights.mapping.yaml --schema $(MAPPING_SCHEMA)
	@$(UV) run --no-project validation/validate.py examples/sap_business_partner.ontology.yaml --schema $(ONTOLOGY_SCHEMA)
	@$(UV) run --no-project validation/validate.py examples/sap_business_partner.semantic_model.yaml
	@$(UV) run --no-project validation/validate.py examples/sap_business_partner.mapping.yaml --schema $(MAPPING_SCHEMA)
	@$(UV) run --no-project validation/validate.py examples/people.ontology.yaml --schema $(ONTOLOGY_SCHEMA)
	@$(UV) run --no-project validation/validate.py examples/people.semantic_model.yaml
	@$(UV) run --no-project validation/validate.py examples/people.mapping.yaml --schema $(MAPPING_SCHEMA)
	@$(UV) run --no-project validation/validate.py examples/procurement_fulfillment.ontology.yaml --schema $(ONTOLOGY_SCHEMA)
	@$(UV) run --no-project validation/validate.py examples/procurement_fulfillment.semantic_model.yaml
	@$(UV) run --no-project validation/validate.py examples/procurement_fulfillment.mapping.yaml --schema $(MAPPING_SCHEMA)
	@echo "--- Canonical example validation complete ---"

.PHONY: test-examples
test-examples: DEPENDENCIES := $(UV)
test-examples: ## Run the executable examples
	$(call check_deps,$(DEPENDENCIES))
	@$(UV) run --project ost --locked ost -v -d examples examples

.PHONY: test-validation
test-validation: DEPENDENCIES := $(UV)
test-validation: ## Run validator unit and pytest suites
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Running validator unit tests ---"
	@$(UV) run --no-project validation/test_validate.py
	@echo "--- Running validator pytest tests ---"
	@$(UV) run --no-project --with pytest --with pyyaml --with jsonschema --with sqlglot -m pytest validation/tests/
	@echo "--- Validator tests complete ---"

##@ Python SDK

.PHONY: python-setup
python-setup: DEPENDENCIES := $(UV)
python-setup: ## Create and sync the Python SDK virtual environment
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Syncing Python SDK environment ---"
	@$(UV) sync --directory $(PYTHON_DIR)
	@echo "--- Python SDK environment ready ---"

.PHONY: test-python
test-python: python-setup ## Run Python SDK tests
	@echo "--- Running Python SDK tests ---"
	@$(UV) run --directory $(PYTHON_DIR) pytest
	@echo "--- Python SDK tests complete ---"

.PHONY: python-build
python-build: python-setup ## Build Python SDK sdist and wheel
	@echo "--- Building Python SDK distributions ---"
	@$(UV) build --directory $(PYTHON_DIR) --clear
	@echo "--- Python SDK distributions built ---"

.PHONY: python-clean
python-clean: ## Remove Python SDK build artifacts and environment
	@echo "--- Removing Python SDK environment and build artifacts ---"
	@rm -rf $(PYTHON_DIR)/.mypy_cache $(PYTHON_DIR)/.pytest_cache $(PYTHON_DIR)/.ruff_cache $(PYTHON_DIR)/.venv $(PYTHON_DIR)/dist
	@find $(PYTHON_DIR) -type d -name "__pycache__" -prune -exec rm -rf {} +
	@echo "--- Python SDK cleanup complete ---"

##@ Spec

.PHONY: spec-check
spec-check: DEPENDENCIES := $(UV)
spec-check: ## Verify spec.yaml enums match ossie-schema.json
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Checking generated spec types ---"
	@$(UV) run --no-project scripts/generate-spec-types.py --check
	@echo "--- Generated spec types are in sync ---"

.PHONY: spec-generate
spec-generate: DEPENDENCIES := $(UV)
spec-generate: ## Regenerate spec.yaml enums from ossie-schema.json
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Regenerating spec types ---"
	@$(UV) run --no-project scripts/generate-spec-types.py --apply
	@echo "--- Generated spec types updated ---"

.PHONY: test-scripts
test-scripts: DEPENDENCIES := $(UV) git
test-scripts: ## Run specification script unit tests
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Running specification script unit tests ---"
	@$(UV) run --no-project -m unittest discover -s scripts/tests
	@echo "--- Specification script unit tests complete ---"

##@ Grammar

.PHONY: test-grammar
test-grammar: DEPENDENCIES := $(UV) java
test-grammar: ## Run ANTLR4 expression grammar tests
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Running expression grammar tests ---"
	@$(UV) run --no-project --with pytest --with pyyaml --with antlr4-python3-runtime==4.13.2 -m pytest core-spec/grammar/tests/
	@echo "--- Expression grammar tests complete ---"

##@ OST

.PHONY: ost-setup
ost-setup: DEPENDENCIES := $(UV)
ost-setup: ## Create and sync the OST virtual environment
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Syncing OST environment ---"
	@$(UV) sync --directory $(OST_DIR)
	@echo "--- OST environment ready ---"

.PHONY: test-ost
test-ost: ost-setup ## Run OST unit tests and packaged scripts
	@echo "--- Running OST unit tests ---"
	@$(UV) run --directory $(OST_DIR) pytest
	@echo "--- Running OST packaged scripts ---"
	@$(UV) run --directory $(OST_DIR) ost tests/scripts
	@echo "--- OST tests complete ---"

.PHONY: ost-clean
ost-clean: ## Remove OST environment and caches
	@echo "--- Removing OST environment and caches ---"
	@rm -rf $(OST_DIR)/.mypy_cache $(OST_DIR)/.pytest_cache $(OST_DIR)/.ruff_cache $(OST_DIR)/.venv
	@find $(OST_DIR) -type d -name "__pycache__" -prune -exec rm -rf {} +
	@echo "--- OST cleanup complete ---"

##@ Compliance

.PHONY: compliance
compliance: compliance-test compliance-validate ## Run compliance tests and validate fixtures

.PHONY: compliance-test
compliance-test: DEPENDENCIES := $(UV)
compliance-test: ## Run portability grader tests
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Running compliance grader tests ---"
	@PYTHONPATH=compliance/portability/grader $(UV) run --no-project --with pytest --with pyyaml --with sqlglot -m pytest compliance/portability/grader/test_grade.py
	@echo "--- Compliance grader tests complete ---"

.PHONY: compliance-validate
compliance-validate: DEPENDENCIES := $(UV)
compliance-validate: ## Validate compliance models and portability fixtures
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Validating compliance fixtures ---"
	@$(UV) run --no-project validation/validate.py compliance/portability/m*/*.ossie.yaml compliance/query/scott/scott_model.ossie.yaml compliance/wide_table/*/*.ossie.yaml
	@echo "--- Compliance fixture validation complete ---"

.PHONY: compliance-query
compliance-query: DEPENDENCIES := $(UV)
compliance-query: ## Run query compliance cases with the ost runner
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Running query compliance cases ---"
	@$(UV) run --project ost ost -d compliance compliance/query
	@echo "--- Query compliance cases complete ---"

.PHONY: compliance-wide-table
compliance-wide-table: DEPENDENCIES := $(UV)
compliance-wide-table: ## Run wide table compliance cases with the ost runner
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Running wide table compliance cases ---"
	@$(UV) run --project ost ost -d compliance compliance/wide_table
	@echo "--- Wide table compliance cases complete ---"

##@ Quality

.PHONY: license
license: DEPENDENCIES := java curl
license: ## Run Apache RAT license header check
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Running license header check ---"
	@dev/check-license
	@echo "--- License header check complete ---"

.PHONY: pre-commit
pre-commit: DEPENDENCIES := $(UV)
pre-commit: ## Run all pre-commit hooks
	$(call check_deps,$(DEPENDENCIES))
	@echo "--- Running pre-commit hooks ---"
	@$(PRECOMMIT) run --all-files
	@echo "--- Pre-commit hooks complete ---"

##@ Dependencies

.PHONY: check-dependencies
check-dependencies: ## Check if all requested dependencies are present
	$(call check_deps,$(DEPENDENCIES))

.PHONY: check-brew
check-brew: ## Check Homebrew installation
	@echo "--- Checking Homebrew installation ---"
	@if command -v brew >/dev/null 2>&1; then \
		echo "--- Homebrew is installed ---"; \
	else \
		echo "--- Homebrew is not installed. Aborting ---"; \
		exit 1; \
	fi

.PHONY: install-dependencies-brew
install-dependencies-brew: check-brew ## Install missing dependencies with Homebrew
	@echo "--- Checking and installing dependencies for this target ---"
	@for dependency in $(DEPENDENCIES); do \
		if command -v $$dependency >/dev/null 2>&1; then \
			echo "$$dependency is installed."; \
		else \
			case $$dependency in \
				java) \
					echo "Java is required for 'make license'. Install Java 11+ manually or run 'brew install openjdk'." ;; \
				*) \
					echo "Installing $$dependency with Homebrew..."; \
					brew install $$dependency; \
					echo "$$dependency installed." ;; \
			esac; \
		fi; \
	done
	@echo "--- All requested dependencies checked/installed ---"

.PHONY: install-optional-dependencies-brew
install-optional-dependencies-brew: ## Install optional dependencies with Homebrew
	@$(MAKE) --no-print-directory install-dependencies-brew DEPENDENCIES="$(OPTIONAL_DEPENDENCIES)"

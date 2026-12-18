# Developer utilities. Run `make` or `make help` to list targets.
#
# Personal settings (profiles, model ID) go in local.mk, which is gitignored:
#   TARGET_PROFILE = <test-account-profile>
#   PLATFORM_PROFILE = <bedrock-profile>
#   MODEL = <bedrock-model-or-inference-profile-id>
-include local.mk

# A test directory: its lab.yaml settings, merged with those of its parents (ADR 0013).
TEST             ?= products/example/first-time-setup
TARGET_PROFILE   ?=
PLATFORM_PROFILE ?=
BEDROCK_REGION   ?= us-west-2
MODEL            ?=
JUDGE_MODEL      ?=
ARGS             ?=
RUN              ?= $(lastword $(sort $(wildcard runs/*/)))
TEST_PROFILE     ?=
TEST_STACK_ARGS  ?=
VERSION          ?=
# Optional name of a separate platform copy (e.g. perf); empty = the default platform.
DEPLOYMENT       ?=
PLATFORM_STACK   := CustomerAgentLabPlatform$(if $(DEPLOYMENT),-$(DEPLOYMENT))
TEST_STACK       := customer-agent-lab-test-account$(if $(DEPLOYMENT),-$(DEPLOYMENT))

UV  := uv
CLI := $(UV) run customer-agent-lab
CDK := cd infra/platform && $(if $(PLATFORM_PROFILE),AWS_PROFILE=$(PLATFORM_PROFILE)) CDK_DEFAULT_REGION=$(BEDROCK_REGION) npx --yes aws-cdk@2 $(if $(DEPLOYMENT),-c deployment=$(DEPLOYMENT) -c customerBucketPrefix=cal$(DEPLOYMENT))
# Platform options for commands that call the deployed platform (ADR 0019: no `cloud` prefix).
PLATFORM_OPTS := $(if $(PLATFORM_PROFILE),--profile $(PLATFORM_PROFILE)) --region $(BEDROCK_REGION) --stack $(PLATFORM_STACK)

.DEFAULT_GOAL := help
.PHONY: help install lint format format-check test validate identifiers hooks check run judge report runs bundle cdk-synth cdk-diff cdk-deploy release cloud-run cloud-fetch cloud-tail cloud-cleanup cloud-sweep cleanup test-account-deploy clean clean-runs

help: ## Show this help
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  \033[36m%-13s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@echo
	@echo "  run settings: TEST=$(TEST) BEDROCK_REGION=$(BEDROCK_REGION)"
	@echo "                TARGET_PROFILE=$(or $(TARGET_PROFILE),<unset>) PLATFORM_PROFILE=$(or $(PLATFORM_PROFILE),<default chain>) MODEL=$(or $(MODEL),<unset>)"

install: ## Install dependencies and the Playwright browser
	$(UV) sync
	$(UV) run playwright install chromium

lint: ## Run ruff lint
	$(UV) run ruff check .

format: ## Format code and apply lint fixes
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

format-check: ## Check formatting without changing files
	$(UV) run ruff format --check .

test: ## Run unit tests
	$(UV) run pytest

validate: ## Validate the sample lab.yaml files and tests
	$(CLI) validate products/

identifiers: ## Check tracked files for real account IDs and private identifiers
	python3 scripts/check_identifiers.py

hooks: ## Install the git hooks (identifier check on commit and commit message)
	git config core.hooksPath scripts/git-hooks

check: lint format-check test validate identifiers ## Run everything CI runs

run: ## Run a test locally (needs TARGET_PROFILE and MODEL; extra flags via ARGS)
	@test -n "$(TARGET_PROFILE)" || { echo "TARGET_PROFILE is required (a dedicated test account profile)"; exit 1; }
	@test -n "$(MODEL)" || { echo "MODEL is required (Bedrock model or inference profile ID)"; exit 1; }
	$(CLI) run $(TEST) --local \
		--target-profile $(TARGET_PROFILE) \
		$(if $(PLATFORM_PROFILE),--platform-profile $(PLATFORM_PROFILE)) \
		--bedrock-region $(BEDROCK_REGION) --model $(MODEL) $(ARGS)

judge: ## Judge a run and write its report (RUN=runs/<run_id>, default: latest)
	@test -n "$(RUN)" || { echo "no runs found; set RUN=runs/<run_id>"; exit 1; }
	$(CLI) judge $(RUN) \
		$(if $(PLATFORM_PROFILE),--platform-profile $(PLATFORM_PROFILE)) \
		--bedrock-region $(BEDROCK_REGION) $(if $(JUDGE_MODEL),--model $(JUDGE_MODEL))

report: ## Re-render report.md from report.json without a model (RUN=..., default: latest)
	@test -n "$(RUN)" || { echo "no runs found; set RUN=runs/<run_id>"; exit 1; }
	$(CLI) report $(RUN)

bundle: ## Build the AgentCore Runtime code bundle (Linux arm64) into build/runtime (cdk does this too)
	$(UV) run python scripts/build_runtime_bundle.py

cdk-synth: ## Synthesize the platform stack
	$(CDK) synth --quiet

cdk-diff: ## Show what cdk-deploy would change
	$(CDK) diff

cdk-deploy: ## Deploy the platform stack (S3, runtimes, code interpreter, browser, Lambdas)
	@$(UV) run python scripts/release.py check
	$(CDK) deploy --require-approval broadening

release: ## Bump the version, commit, and tag vVERSION on a clean main (no push; VERSION=0.1.0)
	@test -n "$(VERSION)" || { echo "VERSION is required (MAJOR.MINOR.PATCH, see docs/releasing.md)"; exit 1; }
	@$(UV) run python scripts/release.py cut $(VERSION)

cloud-run: ## Run a test on AgentCore, judge it, and download it (needs MODEL)
	@test -n "$(MODEL)" || { echo "MODEL is required (Bedrock model or inference profile ID)"; exit 1; }
	$(CLI) run $(TEST) --agentcore $(PLATFORM_OPTS) --model $(MODEL) $(ARGS)

cloud-fetch: ## Download a cloud run (RUN_ID=<run_id>)
	@test -n "$(RUN_ID)" || { echo "RUN_ID is required"; exit 1; }
	$(CLI) fetch $(RUN_ID) $(PLATFORM_OPTS)

cloud-tail: ## Follow a running cloud run's journal (RUN_ID=<run_id>)
	@test -n "$(RUN_ID)" || { echo "RUN_ID is required"; exit 1; }
	$(CLI) tail $(RUN_ID) --agentcore $(PLATFORM_OPTS) $(ARGS)

cloud-cleanup: ## Invoke the Janitor for one cloud run (RUN_ID=<run_id>; ARGS="--dry-run <test_dir>")
	@test -n "$(RUN_ID)" || { echo "RUN_ID is required"; exit 1; }
	$(CLI) cleanup --agentcore --run-id $(RUN_ID) $(PLATFORM_OPTS) $(ARGS)

cloud-sweep: ## Invoke the Janitor's TTL sweep now (ARGS="--dry-run <test_dir>")
	$(CLI) cleanup --agentcore --sweep $(PLATFORM_OPTS) $(ARGS)

cleanup: ## Local Janitor for one run (RUN_ID=<run_id>; needs TARGET_PROFILE; ARGS=--dry-run)
	@test -n "$(RUN_ID)" || { echo "RUN_ID is required"; exit 1; }
	$(CLI) cleanup $(TEST) --local --run-id $(RUN_ID) $(if $(TARGET_PROFILE),--target-profile $(TARGET_PROFILE)) $(ARGS)

test-account-deploy: ## Deploy infra/test_account into TEST_PROFILE's account (TEST_STACK_ARGS=Key=Value ...)
	@test -n "$(TEST_PROFILE)" || { echo "TEST_PROFILE is required (a dedicated test account)"; exit 1; }
	aws cloudformation deploy --profile $(TEST_PROFILE) --region $(BEDROCK_REGION) \
		--stack-name $(TEST_STACK) \
		--template-file infra/test_account/template.yaml \
		--capabilities CAPABILITY_NAMED_IAM \
		--tags customer-agent-lab=test-account \
		$(if $(or $(DEPLOYMENT),$(TEST_STACK_ARGS)),--parameter-overrides \
			$(if $(DEPLOYMENT),NamePrefix=customer-agent-lab-$(DEPLOYMENT)) $(TEST_STACK_ARGS))

runs: ## List local runs with their outcome
	@$(UV) run customer-agent-lab runs

clean: ## Remove caches and build artifacts
	rm -rf .pytest_cache .ruff_cache dist build
	find . -name __pycache__ -type d -not -path './.venv/*' -prune -exec rm -rf {} +

clean-runs: ## Delete local run output in runs/ (asks first)
	@test -d runs || { echo "no runs/ directory"; exit 0; }
	@printf "Delete all local runs in runs/? [y/N] "; read ans; \
		case "$$ans" in y|yes) rm -rf ./runs && echo "deleted runs/";; *) echo "aborted";; esac

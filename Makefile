# Rivus Product — UI + API + MCP. Engine logic comes from the Platform repo's
# rivus-platform .so wheel.
#
#   make rivus            # everything: LFS wheel + venv + moto + UI/API on hashed ports
#   make setup            # just the prerequisites (venv + wheel + moto seed)
#
# A fresh clone needs no manual `git lfs pull` -- the wheel is fetched on demand.

.PHONY: setup venv install rivus _rivus-stop ports moto-up bootstrap-moto test _install-wheel-if-changed _install-requirements-if-changed

PYTHON      ?= python3.13
VENV        := .venv
PYTHON_VENV := $(VENV)/bin/python
PIP_VENV    := $(VENV)/bin/pip
# Content hash of the platform wheel currently installed into $(VENV).
WHEEL_STAMP := $(VENV)/.rivus-platform-wheel-sha256
# Content hash of the requirements.txt last installed into $(VENV).
REQS_STAMP  := $(VENV)/.requirements-sha256
RIVUS_SECRET_FILE := .rivus_secret
RIVUS_LOG_LEVEL ?= debug
RIVUS_ENV ?= local
export MOTO_PORT ?= 4566
export MOTO_ACCOUNT_ID ?= 297195401577

RIVUS_BRANCH ?= $(shell git branch --show-current 2>/dev/null || echo main)
_RIVUS_PORTS := $(shell \
  _b="product:$(RIVUS_BRANCH)"; \
  _base=$$(python3 -c "import hashlib,sys; b=sys.argv[1]; print(9100+(int(hashlib.md5(b.encode()).hexdigest(),16)%500)*4)" "$$_b"); \
  echo "$$_base $$(($$_base+1))")
RIVUS_PORT    ?= $(word 1,$(_RIVUS_PORTS))
RIVUS_UI_PORT ?= $(word 2,$(_RIVUS_PORTS))

UNAME_S := $(shell uname -s)
ifeq ($(UNAME_S),Darwin)
  WHEEL_PLAT := macosx
  # Approximate, for the LFS-pointer guard's "you got metadata, not the wheel"
  # message only. The Linux wheel is larger because gcc-built extensions keep
  # more even after stripping; a single hardcoded number misleads one platform.
  WHEEL_APPROX_MB := 39
else
  WHEEL_PLAT := linux
  WHEEL_APPROX_MB := 50
endif
# Local checkout of the Platform repo (the monorepo that builds the wheel below).
RIVUS_PLATFORM_REPO ?= $(wildcard ../rivus)
RIVUS_PLATFORM_WHEEL ?= $(firstword \
  $(wildcard dist/wheels/rivus_platform-*$(WHEEL_PLAT)*.whl) \
  $(wildcard vendor/wheels/rivus_platform-*$(WHEEL_PLAT)*.whl) \
  $(wildcard $(RIVUS_PLATFORM_REPO)/dist/wheels/rivus_platform-*$(WHEEL_PLAT)*.whl))

define require-venv
	@test -x "$(PYTHON_VENV)" || (echo "Run: make setup"; exit 1)
endef

# A fresh clone has an LFS *pointer* (a few hundred bytes of metadata) where the
# wheel should be, and pip installs it without complaint -- you get a venv with
# no engine in it and a confusing ImportError later. Fetch it rather than print
# instructions: "it didn't work until I ran the second command" is a bug, not a
# user error.
#
# The `git lfs pull --include=` below is scoped to vendor/wheels/ deliberately:
# that is the only LFS-tracked wheel path (.gitattributes). RIVUS_PLATFORM_WHEEL
# can also resolve to dist/wheels/ or $(RIVUS_PLATFORM_REPO)/dist/wheels/, but
# those are gitignored local build output and never carry LFS pointers. If one
# somehow did, the post-pull re-check still refuses to hand a pointer to pip --
# it would just report the LFS-quota cause rather than the real one.
define require-wheel
	@if [ -z "$(RIVUS_PLATFORM_WHEEL)" ]; then \
	  echo "ERROR: no rivus-platform wheel for this platform ($(WHEEL_PLAT))."; \
	  echo "  Expected: vendor/wheels/rivus_platform-*$(WHEEL_PLAT)*.whl"; \
	  echo "  If this is a fresh clone: git lfs install && git lfs pull"; \
	  echo "  Or point at one: make setup RIVUS_PLATFORM_WHEEL=/path/to/rivus_platform-*.whl"; \
	  exit 1; \
	fi
	@if head -c 64 "$(RIVUS_PLATFORM_WHEEL)" 2>/dev/null | grep -q 'git-lfs.github.com'; then \
	  echo "$(RIVUS_PLATFORM_WHEEL) is a Git LFS pointer; fetching (~$(WHEEL_APPROX_MB)MB)..."; \
	  command -v git-lfs >/dev/null 2>&1 || { \
	    echo "ERROR: git-lfs is not installed, so the wheel cannot be fetched."; \
	    echo "  macOS: brew install git-lfs && git lfs install"; \
	    echo "  Debian/Ubuntu: apt-get install git-lfs && git lfs install"; \
	    exit 1; \
	  }; \
	  git lfs pull --include="vendor/wheels/*$(WHEEL_PLAT)*.whl" || { \
	    echo "ERROR: git lfs pull failed -- cannot fetch the platform wheel."; exit 1; }; \
	fi
	@if head -c 64 "$(RIVUS_PLATFORM_WHEEL)" 2>/dev/null | grep -q 'git-lfs.github.com'; then \
	  echo "ERROR: $(RIVUS_PLATFORM_WHEEL) is STILL a Git LFS pointer after git lfs pull."; \
	  echo "  Check LFS quota/auth on this repo, then retry."; \
	  exit 1; \
	fi
endef

ports:
	@echo "RIVUS_BRANCH=$(RIVUS_BRANCH)"
	@echo "User UI:  http://localhost:$(RIVUS_UI_PORT)"
	@echo "API/MCP:  http://localhost:$(RIVUS_PORT)/mcp"
	@echo "Storage:  moto :$(MOTO_PORT) (RIVUS_ENV=$(RIVUS_ENV))"

# Unit tests. No moto process needed — these import rivus.server / rivus.mcp.tools
# and exercise pure helpers, but module import still reads the storage config.
test:
	$(call require-venv)
	@set -a; . ./rivus.env.validate; \
	  RIVUS_MCP_PUBLIC_URL="http://localhost:$(RIVUS_PORT)/mcp"; set +a; \
	  $(PYTHON_VENV) -m pytest tests $(PYTEST_ARGS)

moto-up:
	$(call require-venv)
	@MOTO_PYTHON="$(PYTHON_VENV)" MOTO_ACCOUNT_ID="$(MOTO_ACCOUNT_ID)" bash scripts/moto-up.sh

bootstrap-moto: moto-up
	@set -a; . ./rivus.env.local; set +a; \
	  $(PYTHON_VENV) scripts/bootstrap_moto.py; \
	  $(PYTHON_VENV) scripts/seed_product_fixture.py

venv:
	@$(PYTHON) -c "import sys; v=sys.version_info; sys.exit(0) if (v.major,v.minor)>=(3,13) else (print('Python 3.13+ required'), sys.exit(1))"
	@if [ ! -x "$(PYTHON_VENV)" ]; then $(PYTHON) -m venv "$(VENV)"; fi

install: venv
	@$(MAKE) --no-print-directory _install-requirements-if-changed
	@$(MAKE) --no-print-directory _install-wheel-if-changed

# `make rivus` depends on this whole chain now, so nothing here may cost a
# network round-trip on an unchanged tree. `pip install --upgrade pip setuptools
# wheel` unpinned hits PyPI every single time -- which also breaks `make rivus`
# outright with no network -- and `pip install -r requirements.txt` re-resolves
# the full file. Gate both on requirements.txt's content hash so a restart loop
# stays fast AND offline-capable.
_install-requirements-if-changed:
	$(call require-venv)
	@new=$$($(PYTHON_VENV) -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" requirements.txt); \
	old=$$(cat "$(REQS_STAMP)" 2>/dev/null || echo none); \
	state=$$($(PYTHON_VENV) scripts/venv_state.py requirements requirements.txt); \
	if [ "$$new" != "$$old" ] || [ "$$state" != "ok" ]; then \
	  if [ "$$new" = "$$old" ]; then echo "requirements.txt unchanged but venv drifted -- $$state"; \
	  else echo "requirements.txt changed -- installing (needs network)"; fi; \
	  $(PIP_VENV) install --upgrade pip setuptools wheel && \
	  $(PIP_VENV) install -r requirements.txt && printf '%s' "$$new" > "$(REQS_STAMP)"; \
	else \
	  echo "Python requirements already current"; \
	fi

# The wheel's version string is a constant 0.1.0 across every rebuild, so pip
# cannot tell a new wheel from the installed one and a plain `pip install` is a
# silent no-op -- which is why the install is --force-reinstall. But forcing it
# unconditionally re-unpacks ~$(WHEEL_APPROX_MB)MB on every `make rivus`, so
# gate it on the wheel's actual content hash instead of trusting the version.
#
# The hash ALONE is not a sufficient gate -- it describes the wheel FILE, not
# the venv. scripts/venv_state.py checks what is actually installed; see its
# docstring for why an entry-point probe is not enough.
_install-wheel-if-changed:
	$(call require-venv)
	$(call require-wheel)
	@new=$$($(PYTHON_VENV) -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" "$(RIVUS_PLATFORM_WHEEL)"); \
	old=$$(cat "$(WHEEL_STAMP)" 2>/dev/null || echo none); \
	state=$$($(PYTHON_VENV) scripts/venv_state.py wheel "$(RIVUS_PLATFORM_WHEEL)"); \
	if [ "$$new" != "$$old" ] || [ "$$state" != "ok" ]; then \
	  if [ "$$new" = "$$old" ]; then echo "Wheel unchanged but venv drifted -- $$state"; \
	  else echo "Platform wheel changed -- installing $(RIVUS_PLATFORM_WHEEL)"; fi; \
	  $(PIP_VENV) install --force-reinstall "$(RIVUS_PLATFORM_WHEEL)" && printf '%s' "$$new" > "$(WHEEL_STAMP)"; \
	else \
	  echo "Platform wheel already current ($$(basename $(RIVUS_PLATFORM_WHEEL)))"; \
	fi

setup: install $(RIVUS_SECRET_FILE)
	@if [ ! -f rivus.env ]; then \
	  printf 'RIVUS_INTERNAL_SERVICE_TOKEN=%s\n' "$$(openssl rand -hex 32)" > rivus.env; \
	  echo "Wrote gitignored rivus.env (token only; storage is moto)"; \
	fi
	@mkdir -p logs /tmp/rivus-product-data
	@$(MAKE) bootstrap-moto
	@echo "Product setup complete (local moto). Run: make rivus"

$(RIVUS_SECRET_FILE):
	@umask 077 && tmp=$$(mktemp .rivus_secret.XXXXXX) && openssl rand -hex 32 > "$$tmp" && mv "$$tmp" $(RIVUS_SECRET_FILE) && chmod 600 $(RIVUS_SECRET_FILE)

_rivus-stop:
	@for p in $(RIVUS_PORT) $(RIVUS_UI_PORT); do \
	  lsof -ti:$$p 2>/dev/null | xargs kill -TERM 2>/dev/null || true; \
	done; sleep 0.3

# Depends on setup, not just the secret file: setup is now idempotent and cheap
# when nothing changed (the wheel install is content-hash gated, LFS is fetched
# on demand), so `make rivus` on a fresh clone -- or after a pull that moved the
# wheel -- just works instead of failing halfway with instructions.
# setup already runs bootstrap-moto, so this target no longer repeats it.
rivus: setup
	$(call require-venv)
	@$(MAKE) _rivus-stop
	@chmod 600 $(RIVUS_SECRET_FILE)
	@echo "Building UI..."
	cd ui && npm install --silent && npm run build
	@echo ""
	@echo "  User UI:  http://localhost:$(RIVUS_UI_PORT)   (not prod app.rivus.global)"
	@echo "  API/MCP:  http://localhost:$(RIVUS_PORT)/mcp"
	@echo "  Storage:  local moto on :$(MOTO_PORT) (RIVUS_ENV=$(RIVUS_ENV); not AWS)"
	@echo ""
	@_server_secret=$$(cat $(RIVUS_SECRET_FILE)); \
	set -a; \
	if [ -f "./rivus.env.$(RIVUS_ENV)" ]; then . "./rivus.env.$(RIVUS_ENV)"; \
	else . ./rivus.env.local; fi; \
	[ -f rivus.env ] && . ./rivus.env; \
	if [ "$${RIVUS_ENV}" = "local" ] || [ "$${RIVUS_ENV}" = "validate" ]; then \
	  AWS_ENDPOINT_URL="http://localhost:$(MOTO_PORT)"; \
	  RIVUS_DYNAMO_TABLE=rivus-store; \
	  RIVUS_SIGNALS_TABLE=rivus-signals; \
	  RIVUS_S3_BUCKET=rivus-297195401577-artifacts; \
	  S3_BUCKET=$${RIVUS_S3_BUCKET}; \
	  AWS_ACCESS_KEY_ID=test; \
	  AWS_SECRET_ACCESS_KEY=test; \
	  AWS_SECRETS_ENABLED=false; \
	fi; \
	set +a; \
	if [ "$${RIVUS_ENV}" = "local" ] || [ "$${RIVUS_ENV}" = "validate" ]; then \
	  case "$${RIVUS_DYNAMO_TABLE}" in \
	    *staging*|*prod*) echo "ERROR: RIVUS_ENV=$${RIVUS_ENV} must use moto table rivus-store, not $${RIVUS_DYNAMO_TABLE}"; exit 1;; \
	  esac; \
	  if [ "$${AWS_ENDPOINT_URL}" != "http://localhost:$(MOTO_PORT)" ]; then \
	    echo "ERROR: RIVUS_ENV=$${RIVUS_ENV} must set AWS_ENDPOINT_URL=http://localhost:$(MOTO_PORT)"; exit 1; \
	  fi; \
	  if [ -z "$${RIVUS_DYNAMO_TABLE}" ]; then \
	    echo "ERROR: RIVUS_DYNAMO_TABLE is unset"; exit 1; \
	  fi; \
	fi; \
	if [ -z "$${RIVUS_INTERNAL_SERVICE_TOKEN:-}" ]; then echo "ERROR: RIVUS_INTERNAL_SERVICE_TOKEN missing"; exit 1; fi; \
	export RIVUS_MCP_PUBLIC_URL="http://localhost:$(RIVUS_PORT)/mcp"; \
	trap 'kill $${_ui_pid:-} 2>/dev/null || true; lsof -ti:$(RIVUS_PORT) 2>/dev/null | xargs kill -TERM 2>/dev/null || true; lsof -ti:$(RIVUS_UI_PORT) 2>/dev/null | xargs kill -TERM 2>/dev/null || true' EXIT; \
	( cd ui && VITE_BACKEND_PORT=$(RIVUS_PORT) VITE_UI_PORT=$(RIVUS_UI_PORT) \
	    npm run dev --silent -- --port $(RIVUS_UI_PORT) --strictPort ) & \
	_ui_pid=$$!; \
	RIVUS_SERVER_SECRET="$$_server_secret" \
	$(PYTHON_VENV) -m rivus --log-level $(RIVUS_LOG_LEVEL) --port $(RIVUS_PORT)

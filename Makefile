PYTHON ?= python3
FORGE := $(CURDIR)/forge.py
.DEFAULT_GOAL := test
VERSION ?= 6.18
-include local.mk
SUPPORTED_VERSIONS := 6.18 7.3
ifeq ($(filter $(SUPPORTED_VERSIONS),$(VERSION)),)
$(error Unsupported VERSION '$(VERSION)'; choose one of $(SUPPORTED_VERSIONS))
endif
ifneq ($(words $(VERSION)),1)
$(error Select exactly one VERSION)
endif
include $(CURDIR)/versions/$(VERSION).mk
OUT ?= $(CURDIR)/out/current
KERNEL_SRC ?= $(CURDIR)/src/kernel
MSM_SRC ?= $(CURDIR)/src/msm
VENDOR_SRC ?= $(CURDIR)/src/vendor
COMPAT_SRC ?= $(MSM_SRC)/oneplus-$(VERSION)-compat
TOOLCHAIN ?= $(CURDIR)/src/llvm/bin
MATERIALS ?= $(CURDIR)/device-materials
RUST_TOOLCHAIN ?=
CCACHE ?=
TOOLS_DIR ?=
RECOVERY_BASE ?=
MAGISKBOOT ?=
BOOT_CMDLINE ?=
PARTITION ?= all
ALLOW_MIXED_ARTIFACTS ?= 0
GROUP_ID ?=
MODULE_JOBS ?=
MODULES ?=
ONLY_SELECTED ?= 0
KERNELSU_SRC ?= $(CURDIR)/src/KernelSU
INCREMENTAL ?= 0
FORGE_ARGS ?=
KERNELSU_ARGS ?=

BASE_ARGS = --target "$(TARGET)" --out "$(OUT)" \
	--kernel-src "$(KERNEL_SRC)" --msm-src "$(MSM_SRC)" \
	--vendor-src "$(VENDOR_SRC)" --compat-src "$(COMPAT_SRC)" \
	--toolchain "$(TOOLCHAIN)"
ifneq ($(RUST_TOOLCHAIN),)
BASE_ARGS += --rust-toolchain "$(RUST_TOOLCHAIN)"
endif
ifneq ($(CCACHE),)
BASE_ARGS += --ccache "$(CCACHE)"
endif
ifneq ($(TOOLS_DIR),)
BASE_ARGS += --tools-dir "$(TOOLS_DIR)"
endif
ifneq ($(MODULE_JOBS),)
BASE_ARGS += --module-jobs "$(MODULE_JOBS)"
endif
ifneq ($(MATERIALS),)
BASE_ARGS += --materials "$(MATERIALS)"
endif
ifneq ($(BOOT_CMDLINE),)
BOOT_ARGS += --boot-cmdline "$(BOOT_CMDLINE)"
endif
ifeq ($(ALLOW_MIXED_ARTIFACTS),1)
PACKAGING_ARGS += --allow-mixed-artifacts
endif

.PHONY: test doctor plan config kernel build-modules kernelsu check-group stage image boot system-dlkm recovery verify all print-config

print-config:
	@printf 'VERSION=%s\nTARGET=%s\nOUT=%s\nKERNEL_SRC=%s\nMSM_SRC=%s\nVENDOR_SRC=%s\nCOMPAT_SRC=%s\nTOOLCHAIN=%s\nRUST_TOOLCHAIN=%s\nCCACHE=%s\nMATERIALS=%s\n' \
		"$(VERSION)" "$(TARGET)" "$(OUT)" "$(KERNEL_SRC)" "$(MSM_SRC)" \
		"$(VENDOR_SRC)" "$(COMPAT_SRC)" "$(TOOLCHAIN)" "$(RUST_TOOLCHAIN)" "$(CCACHE)" "$(MATERIALS)"

test:
	$(PYTHON) -m py_compile forge.py buildsys/*.py
	PYTHONPATH=. $(PYTHON) -m unittest discover -s tests -v

doctor:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) doctor

plan:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) plan

config:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) config

kernel:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) kernel

build-modules:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) build-modules $(foreach module,$(MODULES),--module $(module)) $(if $(filter 1,$(INCREMENTAL)),--incremental,) $(if $(filter 1,$(ONLY_SELECTED)),--only-selected,)

kernelsu:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) kernelsu --kernelsu-src "$(KERNELSU_SRC)" $(KERNELSU_ARGS)

check-group:
	@test -n "$(GROUP_ID)" || (echo "GROUP_ID is required" >&2; exit 2)
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) check-group --group-id "$(GROUP_ID)"

stage:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) stage $(PACKAGING_ARGS)

image:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) image --partition $(PARTITION) $(PACKAGING_ARGS)

boot:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) boot $(BOOT_ARGS) $(PACKAGING_ARGS)

system-dlkm:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) system-dlkm $(PACKAGING_ARGS)

recovery:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) recovery --recovery-base "$(RECOVERY_BASE)" $(if $(MAGISKBOOT),--magiskboot "$(MAGISKBOOT)",)

verify:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) verify

all:
	$(PYTHON) $(FORGE) $(BASE_ARGS) $(FORGE_ARGS) all $(BOOT_ARGS) $(if $(filter 1,$(INCREMENTAL)),--incremental,)

# SM7675 kernel, module, and image builder

[简体中文](README.zh-CN.md)

`forge.py` builds the Android GKI kernel and vendor modules for the OnePlus Ace 3V (Audi / SM7675). It packages four Android partition images (`boot`, `vendor_boot`, `vendor_dlkm`, and `system_dlkm`). Build inputs include the kernel and driver sources, toolchains, target manifest, output directory, and device materials. The builder uses the Python standard library and requires Python 3.12 or later.

The target's `images.vendor_boot.recovery_modules_list` selects extra modules for recovery from the build output. Staging copies these modules, their hard dependencies, and any available soft dependencies into the ramdisk and writes `modules.load.recovery`. Normal boot uses its own `modules.load` and retains the same `vendor_dlkm` module set. Recovery verification resolves symbols against the kernel and ramdisk modules only. The host needs libbpf with split and distilled BTF support. The build receipt records the shared library used and its SHA-256 hash.

The module catalog draws on Kbuild declarations in the three source trees and source lists in OnePlus `oplus_local_modules.bzl` files. The builder parses the lists without executing Bazel code. Target manifests can specify output aliases, Kconfig requirements, source generation rules, Make variables, and group-local `KCFLAGS`. Each active cross-repository symlink in MSM must match exactly one rule mapping it into the vendor tree. External modules are grouped by source directory and compatible build variables. Each group runs a symbol-index pass followed by a strict final pass in isolated build directories.

Targets can apply hashed `source_patches` and exact `source_replacements` to isolated source views. Each replacement specifies an expected match count. The build fails if the count differs. `module_parallelism` controls how many independent groups run concurrently in each pass, while `jobs` limits the total number of compiler jobs. Use `--module-jobs N` to override group concurrency locally. Each group has its own output and log.

## Build inputs

SM7675 has two build targets. `VERSION` selects the target and its build inputs. Make defaults to 6.18 and rejects unknown versions.

| Version | Target manifest | Inspect configuration |
| --- | --- | --- |
| 6.18 | `targets/cliffs/sm7675.toml` | `make VERSION=6.18 print-config` |
| 7.3 | `targets/cliffs/sm7675-7.3.toml` | `make VERSION=7.3 print-config` |

Both versions use the same layout. Paths below are relative to the builder root. Use sources and toolchains that match the selected version.

| Variable | Default path | Contents |
| --- | --- | --- |
| `KERNEL_SRC` | `src/kernel/` | Android GKI kernel sources |
| `MSM_SRC` | `src/msm/` | Qualcomm MSM drivers |
| `VENDOR_SRC` | `src/vendor/` | OnePlus driver repository containing `vendor/` |
| `COMPAT_SRC` | `$(MSM_SRC)/oneplus-$(VERSION)-compat/` | Version-specific compatibility sources |
| `TOOLCHAIN` | `src/llvm/bin/` | Android LLVM tools |
| `RUST_TOOLCHAIN` | `src/rust/bin/` (7.3) | `rustc`, `rustdoc`, `rustfmt` with matching `rust-src` installed; unset by default for 6.18 |
| `MATERIALS` | `device-materials/` | [Device materials](#device-materials) for the matching ROM |
| `OUT` | `out/current/` | Build outputs and receipts for the selected version |

Module lists and soft dependencies live in `targets/cliffs/modules/`. Override paths on the command line, in the environment or in an untracked `local.mk`. Use `ifeq ($(VERSION),7.3)` in `local.mk` to scope overrides by version. Do not reuse artifacts across versions.

A target can use `extends` to inherit a TOML file in its directory or a subdirectory. Tables merge recursively; arrays and scalars replace inherited values. Cycles fail. Build identity covers the resolved manifest, source revisions and working tree digests, compatibility sources, toolchains and Rust library sources. Use tested, matching inputs for releases.

The SM7675 target sets `build.kernel_defconfig = "gki_defconfig"`. Kconfig reads it from `arch/arm64/configs/` in the selected kernel and expands it into `$(OUT)/kernel-out/.config`. Custom targets can set `build.kernel_config` instead. Choose one configuration input per target.

`make config FORGE_ARGS=--reuse-output` regenerates `.config` from the latest defconfig, saves `.config.previous`, and writes a normalized `kernel-out/defconfig`. The next `make kernel` reuses the existing Kbuild objects and rebuilds affected parts. When the configuration changes, explicitly allow output reuse and finish the new kernel build before packaging.

`--reuse-output` permits reuse of the directory and saves the previous identity in `build-identity.previous.json`. A full incremental module build skips external Kbuild only when the plan, identity, kernel release, base BTF and both sets of module hashes match. For older receipts missing these fields, run `make kernel FORGE_ARGS=--reuse-output`, then `make build-modules INCREMENTAL=1 FORGE_ARGS=--reuse-output` and `make stage FORGE_ARGS=--reuse-output`. Keep the version and paths consistent throughout.

For a vendor module load-order change alone, rerun `make stage FORGE_ARGS=--reuse-output` before packaging. No module rebuild is necessary if the stored compilation plan and receipts still match. `image` rejects stale staging inputs. The development-only `ALLOW_MIXED_ARTIFACTS=1` (`--allow-mixed-artifacts`) applies to `stage`, `image`, `boot` and `system-dlkm`. It skips source and toolchain identity checks and allows plan changes, but vendor modules must still match the kernel release, base BTF and stripped hashes. Receipts flag mixed staging and images. Packaging mixed staging requires the same flag or a fresh stage. Use clean output and run `verify` for releases.

Module resolution uses the port trees above. WLAN variants use vendor Kbuild and their respective Pineapple GKI profiles.

## Build commands

From the build-system directory, choose one of the command pairs below. Keep the same version and path overrides for every stage.

```sh
make VERSION=6.18 doctor
make VERSION=6.18 all

make VERSION=7.3 doctor
make VERSION=7.3 all
```

The individual stages below are also Make targets. Use `TOOLS_DIR` for Android host tools, `BOOT_CMDLINE` to override boot arguments, and `MODULE_JOBS` to set group concurrency. Pass common options such as `--extra-src NAME=PATH` through `FORGE_ARGS`.

You can also invoke `forge.py` from any directory. Keep whitespace out of Kbuild source, output, and toolchain paths. The CLI defaults to `oneplus-6.18-compat` in the MSM tree. For 7.3, pass `--target`, `--compat-src` and `--rust-toolchain` explicitly.

```sh
python3 /path/to/build-system/forge.py \
  --target /path/to/build-system/targets/cliffs/sm7675.toml \
  --kernel-src /src/android17-6.18-port \
  --msm-src /src/android_kernel_oneplus_sm7675 \
  --vendor-src /src/android_kernel_modules_and_devicetree_oneplus_sm7675 \
  --toolchain /opt/llvm/bin \
  --tools-dir /opt/android-host-tools \
  --out /build/sm7675 \
  plan
```

### Build stages

1. `doctor` checks the source layout, target manifest, module inventory, LLVM, host tools, and device material hashes, then writes `doctor.json` and `plan.json`.
2. `plan` resolves both vendor module lists and writes `plan.json`.
3. `config` expands the kernel configuration and runs `savedefconfig`. `kernel` prepares an isolated output directory, applies the target configuration, and builds the kernel and in-tree modules.
4. `build-modules` compiles external modules and checks their names and `vermagic` against the kernel build.
5. `reuse-staged-modules` handles changes limited to in-tree kernel modules when a matching staging receipt already exists. It checks external module groups, staging tree digests, and module `vermagic`, and records each reused artifact. This stage requires a completed external module build. This stage is CLI-only.
6. `stage` combines compiled modules with device materials, regenerates `modules.dep` and `modules.load`, and writes reproducible staging trees for the vendor images.
7. `image` builds both vendor images. Set `PARTITION=vendor_boot` or `PARTITION=vendor_dlkm` to select one. The default target adds `splashlog_bb` and `ramoops_window`. Standard DT mode rewrites `ramoops_region`; optional settings update CVP interconnects, the five Cliffs VIDC context banks and bootargs. Verification reads back each FDT. Non-Cliffs variants retain their VIDC settings.
8. `boot` packages the existing kernel `Image` with the target boot parameters using the completed kernel output.
9. `system-dlkm` builds the filesystem with GKI modules from the same `kernel-out`, in the target list order, and adds the specified `etc` materials. For ROM compatibility, the default 6.18 target keeps the `lib/modules/android17-6.1/` directory in the image.
10. `verify` checks receipts, AVB footers, EROFS filesystems, and modules read back from the images. `all` builds the kernel and vendor modules, packages and verifies all four images, and writes the final build receipt.

`verify` extracts modules from `vendor_boot`, `vendor_dlkm`, and `system_dlkm`, then compares each imported symbol's CRC with the exports in the actual delivered modules and `vmlinux`. It also checks symbol providers and the kernel release. Results go to `logs/delivered-abi-audit.json`. An external group's `Module.symvers` lists symbol providers, while this check confirms the providers are in the images.

For BTF verification, libbpf parses the modules from the images against the current `vmlinux` and handles relocation of distilled `.BTF.base` metadata. `logs/delivered-btf-audit.json` lists the results, including modules missing BTF. Module receipts record the kernel's `.BTF` digest. When it changes, incremental builds refresh ordinary split-BTF modules even if the symbol CRCs still match. Builds also refresh modules with invalid distilled BTF. Staging rejects outdated BTF receipts.

To investigate an external module group, find its ID in `plan.json` and run `check-group --group-id ID`. This runs only the group's index pass and writes `group-checks/ID.json` and a dedicated log. The complete module stage produces the delivery receipt. On failure, `module-failures.json` identifies the groups and their logs.

### ccache

Both 6.18 and 7.3 build without ccache by default. After installing it, pass `CCACHE=ccache` to Make or set `CCACHE ?= ccache` in `local.mk`. An absolute executable path also works. For direct `forge.py` calls, use `--ccache ccache`.

```sh
make VERSION=6.18 CCACHE=ccache FORGE_ARGS=--reuse-output kernel
make VERSION=7.3 CCACHE=ccache FORGE_ARGS=--reuse-output all
```

ccache caches target C compilation for the kernel, in-tree and external modules, and KernelSU. It does not cache Rust compilation or linking. The builder checks the compiler by content and uses the default cache directory or `CCACHE_DIR`. Run `ccache -s` to inspect hit statistics.

When enabled, the build identity records the ccache path and SHA-256. If you switch modes with an existing output directory, pass `FORGE_ARGS=--reuse-output` to the build stage. Keep the same setting for compilation and subsequent packaging. Kbuild output reuse is independent of ccache.

### Incremental builds

When changing individual external modules, rebuild them in the same output directory.

```sh
make build-modules FORGE_ARGS=--reuse-output MODULES='clk-dummy' INCREMENTAL=1
```

The equivalent CLI is `build-modules --module clk-dummy --incremental`. Repeat `--module` to select more modules. The builder compiles modules that share a Kbuild group together and rebuilds affected consumers when a provider's CRC changes. Incremental builds retain objects from both passes, verify reused binaries by per-module SHA-256, and update delivered modules after every final group succeeds. After editing kernel sources, first run `make kernel FORGE_ARGS=--reuse-output`. Then rerun staging, repackage both vendor images, and run `verify`.

To compile only selected external groups while leaving unrelated stale caches untouched:

```sh
make build-modules MODULES=ufs_qcom ONLY_SELECTED=1 INCREMENTAL=1 FORGE_ARGS=--reuse-output
```

`ONLY_SELECTED=1` maps to `--only-selected`. It builds the selected shared Kbuild groups with strict final modpost, vermagic and BTF checks, without expanding to unrelated stale modules or ABI consumers. Dependency symbols come from the current kernel and cached module indexes; missing dependencies fail the build. Results go to `selected-modules-receipt.json`, leaving the complete module receipt unchanged. This does not certify the remaining modules or images; complete the normal module build and validation before packaging.

In-tree modules also support this option, for example `MODULES=slim-qcom-ngd-ctrl`. Only the corresponding `.ko` targets are passed to kernel Kbuild, preserving the complete `modules.order` and symbol index for other modules. It does not build Image or refresh all in-tree modules. Reusing existing output requires a matching kernel configuration, release and base BTF.

To build all module groups incrementally and refresh the images, run the following command.

```sh
make all MATERIALS=/absolute/device-materials INCREMENTAL=1 FORGE_ARGS=--reuse-output
```

### KernelSU LKM

Use `make VERSION=6.18 kernelsu` or `make VERSION=7.3 kernelsu` to build a separate LKM against the corresponding completed `$(OUT)/kernel-out`. KernelSU sources default to `src/KernelSU/` and can be set with `KERNELSU_SRC`. The builder selects the filename from the `kernelrelease` verified against the kernel receipt:

- 6.18: `$(OUT)/kernelsu/android17-6.18_kernelsu.ko`
- 7.3: `$(OUT)/kernelsu/android18-7.3_kernelsu.ko`

The output includes source and build receipts and ABI/BTF validation. The KernelSU loader resolves non-exported symbols through kallsyms, so modpost permits their use if each symbol exists in the actual `vmlinux`. Exported symbols still undergo CRC checks.

To build KSU against existing `kernel-out` artifacts after the kernel source identity changes, explicitly allow that one mismatch: `make kernelsu KERNELSU_SRC=/path/to/KernelSU KERNELSU_ARGS=--allow-kernel-source-mismatch`. This skips only the kernel source-tree identity comparison; toolchain, config, other source trees, kernel receipt, runtime-symbol, ABI, and BTF checks remain enabled. The build receipt records the override. Use `--profile generic` to omit BakaSU-specific Make options, and `--output-subdir`, `--artifact-name`, and repeatable `--make-variable=CONFIG_NAME=value` to select separate output paths, artifact names, and Kbuild variables.

## Device materials

The builder packages images from compiled kernel and module outputs. It generates the module trees and depmod indexes for both DLKM partitions. Ordered module lists, blocklists, and compatibility soft dependencies live in `targets/cliffs/modules/`. A separate device materials repository can contain the following files.

- `vendor_ramdisk.tar` provides first-stage userspace and fstab, without `lib/modules`.
- `vendor_boot.dtb` and `vendor_boot.bootconfig` come from the matching ROM.
- `vendor_dlkm/etc/` and `system_dlkm/etc/` each retain `NOTICE.xml.gz`, `build.prop`, `fs_config_dirs`, and `fs_config_files` for ROM compatibility.

`targets/cliffs/materials.lock.toml` records the SHA-256 hash of each input file. To prepare the materials from a matching ROM, unpack the inputs and export them with GNU tar using the script below. Choose an output directory that does not already exist.

```sh
bash tools/export-device-materials.sh /absolute/device-materials \
  /inputs/vendor_ramdisk /inputs/vendor_boot.dtb /inputs/vendor_boot.bootconfig \
  /inputs/vendor_dlkm/etc /inputs/system_dlkm/etc
```

The script prints a candidate lock for comparison. Review the differences before updating the release lock when the ROM or file contents change. Commit `vendor_ramdisk.tar` itself to preserve file permissions that Git cannot represent in an unpacked tree.

## GitHub Actions

This workflow builds 6.18 only.

Run **Build Audi 6.18** manually from the Actions tab. The workflow in `.github/workflows/build-audi-6.18.yml` checks out the repositories below. After verifying and uploading the four images, it attempts LKM builds for BakaSU, KernelSU, and SukiSU-Nova sequentially. Each project is cloned separately and its local `kernel/core/init.c` build copy receives the Android GKI VFS namespace import; no upstream repository is modified. LKMs have project/version-specific filenames, receipts, and validation reports. An LKM failure does not affect the already-uploaded four-image artifact and is recorded in the KSU build summary.

The LKM sources are `Baka-SU/BakaSU`, `tiann/KernelSU`, and `SukiSU-Nova/SukiSU-Nova`, cloned from each repository's default branch.

| Purpose | Repository |
| --- | --- |
| GKI kernel | `sm7675-mainline-android/kernel_common` |
| MSM drivers | `sm7675-mainline-android/android_kernel_oneplus_sm7675` |
| OnePlus vendor drivers | `sm7675-mainline-android/android_kernel_modules_and_devicetree_oneplus_sm7675` |
| Device materials | `sm7675-mainline-android/audi-device-materials` |

The **Use workflow from** selector chooses the branch of this builder repository or fork. There are separate workflows for 6.18 (`build-audi-6.18.yml`) and 7.3 (`build-audi-7.3.yml`). The three source repositories and their refs are separate inputs. Set `kernel_repository`, `msm_repository`, or `vendor_repository` to your own `owner/repository`, and use the matching `*_ref` input to select a branch, tag, or commit. The default repositories are public; each workflow defaults to the matching `oneplus/sm7675-6.18` or `oneplus/sm7675-7.3` branch. For releases, use the full commit hashes you tested.

The workflow checks out the default branch of the repository selected by `materials_repository`. Private materials repositories require a read-only `MATERIALS_REPO_TOKEN` secret. The builder checks the SHA-256 hashes of the material files against `targets/cliffs/materials.lock.toml`.

The workflow runs directly on the GitHub-hosted `ubuntu-24.04` x64 runner by default. It installs host dependencies with APT and sets up the Android image tools, erofs-utils, pahole, libbpf, and Rust tools. No container image or repository variables are required to start a build with the public defaults.

The 6.18 workflow downloads `clang-r584948` from the `android17-release` branch. The 7.3 workflow checks out Google's `platform/prebuilts/clang/host/linux-x86` at commit `fa65469748ed5fbc69353a42efb8e20e71d9854c` and uses `clang-r614150`. It also installs Rust 1.99.0 with `rust-src` and `rustfmt`, matching the local 7.3 build toolchain. Both workflows log their toolchain source and pass the toolchain directories to the builder. Clang runs on an x86-64 host and cross-compiles for arm64. The build receipt records the LLVM and Rust binary hashes.

The workflows free space on GitHub-hosted runners before checking out the sources. If more space is needed, use `AUDI_RUNNER` or the `runner` input to select an Ubuntu 24.04 x64 runner with `sudo`, `rustup`, and at least 24 GiB free after checkout and tool setup. Each workflow runs the tests, `doctor`, the full build, and four-image verification. Successful builds upload the four images, a SHA-256 manifest with relative paths, build receipts, and ABI/BTF reports as a versioned artifact (`audi-6.18-four-images` or `audi-7.3-four-images`). Download it from the completed run's **Artifacts** section; no upload variable is required.

The `publish_nightly` workflow input is enabled by default. After image upload, successful images and LKMs are published independently to `nightly-6.18` or `nightly-7.3` prereleases. Each release contains individual image assets plus a versioned `four-images.tar.gz` bundle with all four images and an internal SHA-256 manifest. Asset names include the UTC date and run number; old assets are removed only after the new set uploads successfully. Disable the input to keep the build as Actions artifacts only. Failed builds upload versioned compilation logs and `module-failures.json` artifacts.

## License

The builder is available under the [MIT License](LICENSE). Qualcomm's two module blocklists, [vendor](targets/cliffs/modules/modules.blocklist) and [system DLKM](targets/cliffs/modules/system_dlkm.modules.blocklist), retain their [GPL-2.0-only license](LICENSES/GPL-2.0-only.txt). The source repositories, toolchain, and device materials are distributed separately under their respective terms.

## Output and reuse

`build-identity.json` records build inputs. `modules-receipt.json` and `staging-receipt.json` track modules and staging. `images-receipt.json` and `SHA256SUMS.txt` record image hashes. `all` also writes `build-receipt.json`. With matching kernel output, `boot` and `system-dlkm` can be repackaged independently.

Staging sets file timestamps to the target's `source_date_epoch`. cpio uses reproducible mode, and EROFS fixes the UUID, timestamps, path order, and worker count. The EROFS packer reads `security.selinux` entries from a generated PAX archive so it can build labeled images without elevated privileges.

Bit-for-bit reproducibility also requires the same host environment, including Make, Python, depmod, cpio, lz4, erofs-utils, mkbootimg, avbtool, and the kernel's host build dependencies. Receipts record the packaging and LLVM executables called by the build.

## Tests

```sh
make test
```

Tests use temporary source trees and do not compile actual kernel modules.

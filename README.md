# PFLReview

**Review copied SAP profile changes before mistaking a changed DEFAULT.PFL line for a changed instance setting.**

PFLReview compares two **explicitly paired, scoped** sets of copied default and instance profiles. It shows which selected literal assignment wins in each copied instance profile, which default edit is masked by an unchanged instance override, and when removing an override changes the source but not the selected literal text.

This is a change-review aid for SAP BASIS engineers, not a kernel emulator, SAP configuration validator, vulnerability scanner or change approval. It never connects to SAP, imports profiles, starts services, executes profile commands or modifies profiles. Validate all findings with the appropriate authorized SAP tools and change process. It does not claim actual runtime values.

## Try the included synthetic example

Python 3.11+; zero runtime dependencies. From the source directory:

```sh
python3 -B -m pflreview --version
python3 -B -m pflreview compare examples/before/manifest.json examples/after/manifest.json
```

The command deliberately exits **1** because the invented example contains changes: three selected literal changes, two masked default edits, one source-only change, two unchanged assignments. [Actual redacted CLI JSON output](examples/redacted-review.json) is included. All data in the examples are synthetic and not recommended SAP settings.

For machine-readable output:

```sh
python3 -B -m pflreview compare examples/before/manifest.json examples/after/manifest.json --json
```

**Important:** default output intentionally uses ordinal placeholders for instance/parameter names and retains the source role and line number but not actual file names or values. If you have approval to inspect the data locally, add `--private --json` to see original names, raw assignment text and relative source files for both profile layers. Keep this in a protected environment; never paste private reports into a public issue or chat. The tool writes results to stdout only, never creates a report file itself. Redirect only to a private, approved destination when required.

## Install the exact local wheel

A compatible UV (0.9.18 tested) includes the build backend:

```sh
uv build --offline
# dist/pflreview-1.0.0.tar.gz
# dist/pflreview-1.0.0-py3-none-any.whl
```

Alternatively `python -m pip wheel --no-deps . -w dist` may acquire the declared build-only backend dependency. Neither operation publishes anything.

Create a private virtual environment outside your monitored folders and install the wheel from a known local artifact:

```sh
python3 -m venv /absolute/path/to/pflreview-env
. /absolute/path/to/pflreview-env/bin/activate
python -m pip install --no-index --no-deps /absolute/path/to/pflreview-1.0.0-py3-none-any.whl
python -m pip check
pflreview --version
pflreview compare /path/to/before/manifest.json /path/to/after/manifest.json --json
```

Windows uses the virtual environment's `Scripts` activation/entry point. No registry publication is assumed; do not install by an unverified bare registry package name. Use a reviewed artifact and verify its checksum if obtained from a release.

## Input contract

Place **approved local copies**, not live or active profile paths, in separate baseline and proposed folders. Name each file in a manifest. Example:

```json
{
  "schema_version": 1,
  "default": "DEFAULT.PFL",
  "instances": [
    {"id": "app-a", "profile": "APP_A.PFL"},
    {"id": "app-b", "profile": "APP_B.PFL"}
  ],
  "parameters": ["rdisp/wp_no_dia", "rdisp/max_alt_modes"]
}
```

- Manifest is strict UTF-8 JSON with unique keys. Both manifests must specify the exact same instance IDs and selected parameter names; order does not matter. Baseline and candidate profile filenames may differ. The same instance file can be explicitly assigned to several instance IDs if that reflects the intended copied landscape. The default and instance roles cannot reuse one filename.
- Profile names are simple local filenames within the manifest directory, not paths, hardlinked files, symlinks, Windows reserved device names, devices or FIFOs. Never point at production SAP folders.
- Select scalar parameters you actually intend to review. Names are matched exactly; a differently-cased assignment in either layer is unresolved, not assumed missing. Duplicate or case-colliding keys in one file fail closed. The tool accepts blank lines, full-line `#` comments, and single-line `key = value` assignments (UTF-8, optional BOM, or BOM-marked UTF-16). Unrecognized syntax, includes and ambiguous continuations make the bundle incomplete; no files are followed or commands run.
- The **selected static literal subset** is a single nonempty token of letters, digits and `_.:/,+-`. This is intentionally conservative, not SAP's full parameter grammar. Variables (`$(...)`), environment references, formulas, quotations, inline comments, empty values and compound syntax are unresolved if selected. Unselected ordinary assignments (including startup vector definitions) are stored as text only; they are never executed or expanded. Local replacement names, startup/vector (including Stop_Program) or include directives cannot be selected as scalar parameters.
- If an explicit selected assignment appears in the instance profile, it is chosen over the default assignment, following SAP's documented profile-file hierarchy. With no selected assignment in either copied file, the tool marks it unresolved; it never invents a kernel default. Removing/adding an explicit assignment reports only configured-text presence, not a runtime-value comparison.
- Bound: 64 KiB manifest, 128 instances, 256 selected parameters, at most 10,000 instance/parameter pairs, 2 MiB per profile, 16 MiB aggregate profile bytes per side, 20,000 profile lines, 16,384 characters per line, 10,000 assignments per file and 16 MiB maximum output (conservative earlier cutoff for large reports). Windows uses native file handles and file IDs (local filesystems supporting FileIdInfo only); final-leaf reparse points, remote/device namespaces, alternate streams and unsupported metadata fail closed. POSIX uses no-follow descriptor reads. Reads inspect stable file metadata and recheck every supplied file against its original bytes after collection and again before comparison; not a transactional filesystem snapshot.

## Reading the result

| Classification | What the copied files establish |
|---|---|
| literal-changed | Selected literal text differs. It may or may not alter SAP runtime. |
| source-changed | Same selected literal text, different defining layer (for example removal of an identical override). |
| masked-change | Selected literal text and source unchanged, but an underlying definition changed, normally the default masked by an instance override. |
| explicit-added / explicit-removed | One copied snapshot has no explicit definition. Kernel/default/runtime value is unknown. |
| unresolved | Selected expression/ambiguity unsupported, or neither side has an explicit assignment. |
| unchanged | Same selected literal, source and underlying definition text within the supplied files. |

Line-number moves and comment/outer-whitespace changes alone do not constitute a configuration-text change. The reports retain selected and both-layer locations, and report which definition layers changed. `candidate_variation` counts distinct **known literal** values across instances and states whether every instance has a literal value. Variation is not necessarily a defect: some settings are intended to differ by instance.

| Exit | Meaning |
|---:|---|
| 0 | All selected pairs have unchanged supported literal definitions and sources. This does not approve a change. |
| 1 | At least one supported change; no unresolved selected pairs. |
| 2 | Incomplete, invalid or unsupported input/scope, unresolved selected value or resource limit. May include other valid comparison rows. Do not treat it as a pass. |

For invalid inputs no partial comparison is issued; a safe JSON error code, side/profile ordinal and line (where known) appears on stderr. Unresolved selected values in otherwise parseable bundles are explicitly included in the output report and exit 2. Redacted ordinals are only meaningful within this comparison, not stable anonymized identities across unrelated scopes.

## Why this tool?

SAP already supplies RZ10/RZ11/RSPFPAR, the kernel's `sappfpar`, and configuration validation/monitoring capabilities. Those are the authoritative ways to validate SAP-specific parameters and active values. PFLReview's narrower use is portable, offline **before/after change review over explicit copied-file pairing**, such as identifying masked default edits before a review or handover. It does not replace a generic diff for unselected lines. See [documented motivation and alternatives](docs/RESEARCH.md).

No actual runtime state, dynamic RZ11 changes, kernel defaults, command-line arguments, environment values, startup scripts, includes, SAP metadata, formula semantics, parameter ranges, system-wide parameter constraints or restart requirements are verified. Only this selected subset of copied files is compared. Use SAP's supported maintenance/checking workflow; never edit live profiles based on this tool.

## Testing and support

```sh
python3 -B -m unittest discover -s tests -v
```

Testing evidence for this release: macOS arm64, Python 3.14.3; regression suite, example CLI, offline wheel/source build, clean-env installed entry point. Linux/Windows/Python CI targets are prepared but not locally certified until actual CI results. No real SAP system or customer dataset has been tested. See [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md), [LICENSE](LICENSE).

SAP and its product/transaction identifiers are trademarks of SAP SE. Independent open-source project; no affiliation or endorsement.

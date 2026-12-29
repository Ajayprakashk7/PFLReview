"""Bounded, read-only parsing and comparison of copied profile bundles."""
from dataclasses import dataclass
from pathlib import Path
import json
import hashlib
import os
import re
import stat

MAX_MANIFEST = 64 * 1024
MAX_PROFILE = 2 * 1024 * 1024
MAX_FILE_TOTAL = 16 * 1024 * 1024
MAX_INSTANCES = 128
MAX_PARAMETERS = 256
MAX_COMPARISONS = 10_000
MAX_OUTPUT = 16 * 1024 * 1024
MAX_LINES = 20_000
MAX_LINE = 16_384
MAX_ASSIGNMENTS = 10_000
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
PARAM = re.compile(r"[A-Za-z_][A-Za-z0-9_./-]{0,127}\Z")
LITERAL = re.compile(r"[A-Za-z0-9_.:/,+-]+\Z")


class ReviewError(ValueError):
    """Safe diagnostics: no input text, parameter names or file paths."""
    def __init__(self, code, side=None, profile=None, line=None):
        super().__init__(code)
        self.code, self.side, self.profile, self.line = code, side, profile, line

    def details(self):
        return {k: v for k, v in (
            ("code", self.code), ("side", self.side),
            ("profile", self.profile), ("line", self.line)) if v is not None}


def require(ok, code, side=None, profile=None, line=None):
    if not ok:
        raise ReviewError(code, side, profile, line)


def stable_bytes(path: Path, limit: int) -> bytes:
    """Reject symlinks/special files; bounded read with descriptor checks.
    POSIX no-follow/nonblocking flags when available. Trusted local directory.
    """
    if os.name == "nt":
        from ._windows import stable_bytes as windows_stable_bytes
        return windows_stable_bytes(path, limit)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode), "not-regular-file")
    require(before.st_nlink == 1, "hardlinked-file")
    require(before.st_size <= limit, "input-size-limit")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        first = os.fstat(fd)
        def sig(s):
            return (s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        require(stat.S_ISREG(first.st_mode) and sig(first) == sig(before), "input-changed")
        chunks, size = [], 0
        while True:
            chunk = os.read(fd, min(65536, limit + 1 - size))
            if not chunk:
                break
            chunks.append(chunk); size += len(chunk)
            require(size <= limit, "input-size-limit")
        last = os.fstat(fd)
        current = path.lstat()
        require(size == first.st_size and sig(first) == sig(last) == sig(current), "input-changed")
        return b"".join(chunks)
    finally:
        os.close(fd)


def decode_profile(data: bytes) -> str:
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeError:
        raise ReviewError("unsupported-encoding") from None
    # No hidden line breaks, bidi/control sequences, or NUL bytes.
    require(all(c in "\t\r\n" or (c.isprintable() and c not in "\u2028\u2029") for c in text),
            "unsupported-control-character")
    return text


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate-manifest-key")
        result[key] = value
    return result


def bad_constant(_):
    raise ReviewError("invalid-manifest")


def valid_parameter(name):
    return (isinstance(name, str) and PARAM.fullmatch(name) is not None
            and not name.startswith("_")
            and not name.lower().startswith(("setenv_", "start_program_", "restart_program_", "stop_program_", "execute_", "include"))
            and name.lower() != "include")


def valid_filename(name):
    return (isinstance(name, str) and FILENAME.fullmatch(name) is not None
            and not name.endswith(".")
            and not re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])", name.split(".", 1)[0], re.I))


@dataclass(frozen=True)
class Definition:
    value: str
    line: int
    file: str


@dataclass(frozen=True)
class Profile:
    entries: dict
    folded: dict


@dataclass(frozen=True)
class Bundle:
    default: Profile
    instances: dict[str, Profile]
    parameters: tuple
    manifest_path: Path
    manifest_digest: bytes
    file_digests: tuple
    side: str


def parse_profile(text: str, file: str) -> Profile:
    """Compare lexical assignments only; no SAP kernel or evaluation."""
    entries, canonical = {}, set()
    for line_no, raw in enumerate(text.splitlines(), 1):
        require(line_no <= MAX_LINES, "profile-line-limit", line=line_no)
        require(len(raw) <= MAX_LINE, "line-size-limit", line=line_no)
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            require(not re.match(r"^#\s*include\b", line, re.I), "unsupported-include", line=line_no)
            continue
        # A continuation, include or non-assignment could alter other keys.
        require(not line.endswith("\\"), "unsupported-continuation", line=line_no)
        key, sep, value = line.partition("=")
        key = key.strip()
        require(bool(sep) and PARAM.fullmatch(key) is not None, "unsupported-profile-line", line=line_no)
        require(not key.lower().startswith("include"), "unsupported-include", line=line_no)
        canonical_key = key.casefold()
        require(canonical_key not in canonical, "duplicate-or-case-colliding-key", line=line_no)
        canonical.add(canonical_key)
        require(len(entries) < MAX_ASSIGNMENTS, "profile-assignment-limit", line=line_no)
        entries[key] = Definition(value.strip(), line_no, file)
    return Profile(entries, {key.casefold(): key for key in entries})


def read_manifest(path: Path) -> tuple[dict, bytes]:
    try:
        data = stable_bytes(path, MAX_MANIFEST)
        obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_json,
                         parse_constant=bad_constant)
    except ReviewError:
        raise
    except (ValueError, UnicodeError, RecursionError):
        raise ReviewError("invalid-manifest") from None
    require(isinstance(obj, dict) and set(obj) == {"schema_version", "default", "instances", "parameters"},
            "invalid-manifest-shape")
    require(type(obj["schema_version"]) is int and obj["schema_version"] == 1, "unsupported-manifest-schema")
    require(valid_filename(obj["default"]), "invalid-profile-filename")
    require(isinstance(obj["parameters"], list) and 1 <= len(obj["parameters"]) <= MAX_PARAMETERS,
            "invalid-parameter-scope")
    require(all(valid_parameter(p) for p in obj["parameters"]), "unsupported-parameter-scope")
    require(len({p.casefold() for p in obj["parameters"]}) == len(obj["parameters"]), "duplicate-parameter-scope")
    instances = obj["instances"]
    require(isinstance(instances, list) and 1 <= len(instances) <= MAX_INSTANCES, "invalid-instance-scope")
    require(len(instances) * len(obj["parameters"]) <= MAX_COMPARISONS, "comparison-count-limit")
    labels, file_names = set(), {obj["default"].casefold(): obj["default"]}
    for row in instances:
        require(isinstance(row, dict) and set(row) == {"id", "profile"}, "invalid-instance-entry")
        require(isinstance(row["id"], str) and IDENT.fullmatch(row["id"]) is not None, "invalid-instance-id")
        require(row["id"].casefold() not in labels, "duplicate-instance-id")
        labels.add(row["id"].casefold())
        file = row["profile"]
        require(valid_filename(file), "invalid-profile-filename")
        require(file.casefold() != obj["default"].casefold(), "default-used-as-instance-profile")
        require(file.casefold() not in file_names or file_names[file.casefold()] == file, "case-colliding-profile-name")
        file_names[file.casefold()] = file
    return obj, hashlib.sha256(data).digest()


def load_bundle(path: str | Path, side: str) -> Bundle:
    manifest_path = Path(path).absolute()
    try:
        manifest, manifest_digest = read_manifest(manifest_path)
    except ReviewError as exc:
        raise ReviewError(exc.code, side, "manifest", exc.line) from None
    except (OSError, ValueError, TypeError):
        raise ReviewError("unreadable-manifest", side, "manifest") from None
    cache, digests, total = {}, [], 0
    def read(file, role):
        nonlocal total
        if file in cache:
            return cache[file]
        try:
            data = stable_bytes(manifest_path.parent / file, min(MAX_PROFILE, MAX_FILE_TOTAL - total))
            total += len(data)
            parsed = parse_profile(decode_profile(data), file)
        except ReviewError as exc:
            raise ReviewError(exc.code, side, role, exc.line) from None
        except (OSError, ValueError, TypeError):
            raise ReviewError("unreadable-profile", side, role) from None
        cache[file] = parsed
        digests.append((file, hashlib.sha256(data).digest(), role))
        return parsed
    default = read(manifest["default"], "default")
    instances = {}
    for i, entry in enumerate(sorted(manifest["instances"], key=lambda o: o["id"]), 1):
        instances[entry["id"]] = read(entry["profile"], f"instance-{i:03d}")
    bundle = Bundle(default, instances, tuple(sorted(manifest["parameters"])),
                    manifest_path, manifest_digest, tuple(digests), side)
    verify_bundle(bundle)
    return bundle


def verify_bundle(bundle: Bundle):
    """Second-pass byte equality across all copied files. Not atomic."""
    checks = [(bundle.manifest_path, bundle.manifest_digest, "manifest", MAX_MANIFEST)]
    checks.extend((bundle.manifest_path.parent / file, digest, role, MAX_PROFILE)
                  for file, digest, role in bundle.file_digests)
    for path, expected, role, limit in checks:
        try:
            data = stable_bytes(path, limit)
        except ReviewError as exc:
            raise ReviewError(exc.code, bundle.side, role, exc.line) from None
        except (OSError, ValueError, TypeError):
            raise ReviewError("unreadable-bundle-recheck", bundle.side, role) from None
        require(hashlib.sha256(data).digest() == expected, "bundle-changed", bundle.side, role)



def layer_definition(profile, key):
    # Case variants must not be treated as absent just because this tool
    # does not know the SAP kernel's parameter-name handling.
    if key in profile.entries:
        return profile.entries[key], False
    other = profile.folded.get(key.casefold())
    return (profile.entries[other], True) if other is not None else (None, False)


def state(definition, source, ambiguous, private):
    if definition is None:
        return {"kind": "not-set", "source": None, "line": None}
    kind = ("unresolved" if ambiguous or not LITERAL.fullmatch(definition.value)
            else "literal")
    result = {"kind": kind, "source": source, "line": definition.line}
    if ambiguous:
        result["reason"] = "case-variant"
    elif kind == "unresolved":
        result["reason"] = "unsupported-value-expression"
    if private:
        result.update(file=definition.file, value=definition.value)
    return result


def select(default, instance, key, private):
    d, da = layer_definition(default, key)
    i, ia = layer_definition(instance, key)
    layers = {"default": state(d, "default", da, private),
              "instance": state(i, "instance", ia, private)}
    # An ambiguous differing-case key on either layer may shadow a literal.
    if da or ia:
        chosen = i if i is not None else d
        source = "instance" if i is not None else "default"
        selected = state(chosen, source, True, private)
        raw = None
    else:
        chosen, source = (i, "instance") if i is not None else (d, "default")
        selected = state(chosen, source, False, private)
        raw = chosen.value if chosen is not None else None
    # Keep private text internal; compare only literal values.
    return selected, layers, raw, ((d.value, da) if d is not None else None,
                                   (i.value, ia) if i is not None else None)


def classify(before, after, v1, v2, changed_layers):
    a, b = before["kind"], after["kind"]
    if "unresolved" in (a, b) or (a == b == "not-set"):
        return "unresolved"
    if a == "not-set":
        return "explicit-added"  # kernel default is not inferred
    if b == "not-set":
        return "explicit-removed"
    if v1 != v2:
        return "literal-changed"
    if before["source"] != after["source"]:
        return "source-changed"
    if changed_layers:
        return "masked-change"
    return "unchanged"


def compare(before: Bundle, after: Bundle, private=False) -> dict:
    require(before.parameters == after.parameters, "parameter-scope-mismatch")
    require(set(before.instances) == set(after.instances), "instance-scope-mismatch")
    rows, variations = [], []
    output_estimate = 0
    counts = {name: 0 for name in ("literal-changed", "source-changed", "masked-change",
              "explicit-added", "explicit-removed", "unresolved", "unchanged")}
    ids = sorted(before.instances)
    for j, key in enumerate(before.parameters, 1):
        key_id = key if private else f"parameter-{j:03d}"
        literal_values = set()
        known = 0
        for k, instance in enumerate(ids, 1):
            a, al, v1, raw1 = select(before.default, before.instances[instance], key, private)
            b, bl, v2, raw2 = select(after.default, after.instances[instance], key, private)
            changes = [layer for idx, layer in enumerate(("default", "instance")) if raw1[idx] != raw2[idx]]
            result = classify(a, b, v1, v2, changes)
            counts[result] += 1
            if b["kind"] == "literal":
                known += 1
                literal_values.add(v2)
            row = {"parameter": key_id, "instance": instance if private else f"instance-{k:03d}",
                   "classification": result, "before": a, "after": b, "changed_layers": changes,
                   "layers": {"before": al, "after": bl}}
            # Limit before accumulating a large private report with repeated
            # values across instances, including a conservative indentation allowance.
            output_estimate += len(json.dumps(row, ensure_ascii=True, indent=2)) + 256
            require(output_estimate <= MAX_OUTPUT, "output-size-limit")
            rows.append(row)
        variations.append({"parameter": key_id, "known_literal_instances": known,
                           "distinct_literal_values": len(literal_values),
                           "all_instances_literal": known == len(ids)})
    status = "incomplete" if counts["unresolved"] else "changed" if any(
        n for classification, n in counts.items() if classification != "unchanged") else "unchanged"
    return {"schema_version": 1, "status": status, "privacy": "private" if private else "redacted",
            "scope": {"instances": len(ids), "parameters": len(before.parameters)},
            "counts": counts, "rows": rows, "candidate_variation": variations}

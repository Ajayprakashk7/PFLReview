"""Command-line entry point for PFLReview."""
import argparse
import json
import sys
from . import __version__
from .core import MAX_OUTPUT, ReviewError, compare, load_bundle, verify_bundle


class SafeParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    def error(self, message):
        # argparse's default error can echo private argument paths/values.
        raise ReviewError("invalid-command")


def render_text(report):
    lines = [f"PFLReview {report['status']} — {report['privacy']} output",
             f"Scope: {report['scope']['instances']} instance(s), {report['scope']['parameters']} parameter(s)",
             "Counts: " + ", ".join(f"{k}={v}" for k, v in report["counts"].items())]
    for row in report["rows"]:
        a, b = row["before"], row["after"]
        def fmt(v):
            if v["kind"] == "not-set":
                return "not-set (kernel value unknown)"
            out = f"{v['kind']} from {v['source']} line {v['line']}"
            if "value" in v:
                out += f" file={ascii(v['file'])} value={ascii(v['value'])}"
            return out
        lines.append(f"{ascii(row['instance'])} / {ascii(row['parameter'])}: {row['classification']}; "
                     f"{fmt(a)} -> {fmt(b)}; changed layers: {', '.join(row['changed_layers']) or 'none'}")
    if any(x["distinct_literal_values"] > 1 for x in report["candidate_variation"]):
        lines.append("Candidate literals differ across some instances; this is not a policy verdict.")
    lines.append("Static configured text only — not SAP runtime, parameter validity, or change approval.")
    return "\n".join(lines)


def main(argv=None):
    parser = SafeParser(description="Review copied SAP profile bundles offline.")
    parser.add_argument("--version", action="version", version=f"PFLReview {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=SafeParser)
    cmd = sub.add_parser("compare", help="Compare the same explicit instance/parameter scope")
    cmd.add_argument("baseline", help="Path to baseline manifest.json")
    cmd.add_argument("candidate", help="Path to proposed manifest.json")
    cmd.add_argument("--json", action="store_true", help="Machine-readable redacted output")
    cmd.add_argument("--private", action="store_true", help="Raw names and values; keep strictly local")
    try:
        args = parser.parse_args(argv)
        before, after = load_bundle(args.baseline, "baseline"), load_bundle(args.candidate, "candidate")
        verify_bundle(before)
        verify_bundle(after)
        report = compare(before, after, args.private)
        text = json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) if args.json else render_text(report)
        if len(text.encode("utf-8")) > MAX_OUTPUT:
            raise ReviewError("output-size-limit")
        print(text)
        return {"unchanged": 0, "changed": 1, "incomplete": 2}[report["status"]]
    except ReviewError as exc:
        print(json.dumps({"schema_version": 1, "status": "incomplete", "error": exc.details()}, sort_keys=True), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError):
        print('{"schema_version":1,"status":"incomplete","error":{"code":"local-input-error"}}', file=sys.stderr)
        return 2

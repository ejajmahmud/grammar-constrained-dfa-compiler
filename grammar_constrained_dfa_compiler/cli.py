"""CLI entrypoint for grammar-constrained-dfa-compiler."""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .core import GrammarCompilerError, allowed_next_tokens, compile_schema_to_dfa, validate_full


def _demo_payload() -> Dict[str, Any]:
    return {
        "schema": {
            "type": "object",
            "required": ["verdict", "confidence"],
            "properties": {
                "verdict": {"type": "string", "enum": ["pass", "fail"]},
                "confidence": {"type": "number"},
            },
        },
        "candidates": [
            '{"verdict": "pass", "confidence": 0.94}',
            '{"verdict": "maybe", "confidence": 0.5}',
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="grammar-constrained-dfa-compiler",
        description="Compile JSON Schema subsets to deterministic DFAs for token masking and validation.",
    )
    parser.add_argument("--demo", action="store_true", help="Run built-in schema-to-DFA demo")
    parser.add_argument("--input", type=str, help="Path to JSON payload with 'schema' and 'text'")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    if args.demo:
        demo = _demo_payload()
        dfa = compile_schema_to_dfa(demo["schema"])
        results = [validate_full(dfa, c).to_dict() for c in demo["candidates"]]
        allowed = allowed_next_tokens(dfa, dfa.start_state, ["{", "[", '"', "true"])
        out = {
            "demo": True,
            "num_states": dfa.num_states,
            "start_allowed_tokens": allowed,
            "results": results,
        }
        if args.json:
            print(json.dumps(out, indent=2))
        else:
            print(f"demo num_states={dfa.num_states} accepted={[r['accepted'] for r in results]}")
        return 0

    if not args.input:
        parser.error("Provide --input <path> or --demo")

    try:
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        dfa = compile_schema_to_dfa(payload.get("schema", {}))
        res = validate_full(dfa, payload.get("text", "")).to_dict()
        out = {"num_states": dfa.num_states, **res}
    except (OSError, json.JSONDecodeError, GrammarCompilerError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"accepted={res['accepted']} valid_prefix={res['valid_prefix']} num_states={dfa.num_states}")
    return 0 if res["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

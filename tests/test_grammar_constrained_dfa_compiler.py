import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from grammar_constrained_dfa_compiler import (
    GrammarCompilerError,
    allowed_next_tokens,
    compile_schema_to_dfa,
    validate_full,
    validate_prefix,
)
from grammar_constrained_dfa_compiler.cli import main


class TestGrammarConstrainedDfaCompiler(unittest.TestCase):
    def test_compile_object_enum_and_integer(self):
        schema = {
            "type": "object",
            "required": ["label", "count"],
            "properties": {
                "label": {"type": "string", "enum": ["yes", "no"]},
                "count": {"type": "integer"},
            },
        }
        dfa = compile_schema_to_dfa(schema)
        self.assertTrue(validate_full(dfa, '{"label":"yes","count":42}').accepted)
        self.assertTrue(validate_full(dfa, '{ "label" : "no" , "count" : -7 }').accepted)
        self.assertFalse(validate_full(dfa, '{"label":"maybe","count":42}').accepted)
        self.assertFalse(validate_full(dfa, '{"label":"yes","count":3.14}').accepted)

    def test_prefix_validation_and_token_masking(self):
        schema = {"type": "boolean"}
        dfa = compile_schema_to_dfa(schema)
        pref = validate_prefix(dfa, "tr")
        self.assertTrue(pref.valid_prefix)
        self.assertFalse(pref.accepted)
        masked = allowed_next_tokens(dfa, pref.final_state, ["ue", "ue}", "alse", "xyz"])
        self.assertEqual(masked, ["ue"])

    def test_regex_pattern_and_array_schema(self):
        schema = {
            "type": "array",
            "minItems": 1,
            "items": {"type": "string", "pattern": r"^[a-z]+\d+$"},
        }
        dfa = compile_schema_to_dfa(schema)
        self.assertTrue(validate_full(dfa, '["item1","ok42"]').accepted)
        self.assertFalse(validate_full(dfa, "[]").accepted)
        self.assertFalse(validate_full(dfa, '["ITEM1"]').accepted)

    def test_optional_properties_and_number_type(self):
        schema = {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "integer"},
                "score": {"type": "number"},
            },
        }
        dfa = compile_schema_to_dfa(schema)
        self.assertTrue(validate_full(dfa, '{"id":1}').accepted)
        self.assertTrue(validate_full(dfa, '{"id":1,"score":0.85}').accepted)

    def test_invalid_schema_raises_error(self):
        with self.assertRaises(GrammarCompilerError):
            compile_schema_to_dfa({"type": "unknown_type"})
        with self.assertRaises(GrammarCompilerError):
            compile_schema_to_dfa({"type": "string", "pattern": "[unclosed"})

    def test_cli_demo_and_input(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--demo", "--json"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertTrue(out["results"][0]["accepted"])
        self.assertFalse(out["results"][1]["accepted"])

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dfa.json"
            p.write_text(json.dumps({"schema": {"type": "null"}, "text": "null"}), encoding="utf-8")
            out2 = io.StringIO()
            with redirect_stdout(out2):
                rc2 = main(["--input", str(p), "--json"])
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(out2.getvalue())["accepted"])


if __name__ == "__main__":
    unittest.main()

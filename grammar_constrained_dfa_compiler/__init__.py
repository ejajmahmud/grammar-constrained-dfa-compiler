"""JSON Schema subset to Deterministic Finite Automaton (DFA) compiler and token-mask simulator."""
from .core import (
    CompiledDFA,
    GrammarCompilerError,
    SimulationResult,
    allowed_next_tokens,
    compile_schema_to_dfa,
    validate_full,
    validate_prefix,
)

__version__ = "0.1.0"
__all__ = [
    "CompiledDFA",
    "GrammarCompilerError",
    "SimulationResult",
    "allowed_next_tokens",
    "compile_schema_to_dfa",
    "validate_full",
    "validate_prefix",
]

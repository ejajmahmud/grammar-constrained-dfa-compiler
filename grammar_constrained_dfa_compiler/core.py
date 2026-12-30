"""Core JSON Schema subset NFA->DFA compiler, prefix validator, and token-mask simulator."""
import json
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple


EPSILON = ""
MAX_DFA_STATES = 4096
STRING_BODY_CHARS = (
    [chr(c) for c in range(32, 127) if chr(c) not in {'"', "\\"}]
)
DIGIT_CHARS = list("0123456789")
NONZERO_DIGIT_CHARS = list("123456789")
WORD_CHARS = list("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
LOWER_CHARS = list("abcdefghijklmnopqrstuvwxyz")
UPPER_CHARS = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
WS_CHARS = [" ", "\t", "\n"]


class GrammarCompilerError(ValueError):
    """Raised when a JSON Schema subset or regex pattern cannot be compiled."""


@dataclass(frozen=True)
class CompiledDFA:
    """Deterministic finite automaton transition table compiled from a JSON Schema."""

    start_state: int
    accepting_states: FrozenSet[int]
    transitions: Dict[int, Dict[str, int]]
    num_states: int
    schema_summary: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "start_state": self.start_state,
            "accepting_states": sorted(self.accepting_states),
            "num_states": self.num_states,
            "schema_summary": self.schema_summary,
            "transitions": {str(k): v for k, v in self.transitions.items()},
        }


@dataclass(frozen=True)
class SimulationResult:
    """Result of stepping a candidate prefix or complete JSON string through a DFA."""

    valid_prefix: bool
    accepted: bool
    final_state: Optional[int]
    consumed_chars: int
    error_index: Optional[int]
    expected_next_sample: Tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "valid_prefix": self.valid_prefix,
            "accepted": self.accepted,
            "final_state": self.final_state,
            "consumed_chars": self.consumed_chars,
            "error_index": self.error_index,
            "expected_next_sample": list(self.expected_next_sample),
        }


class _NFABuilder:
    """Thompson NFA builder producing epsilon and character-edge fragments."""

    def __init__(self) -> None:
        self.edges: List[Dict[str, Set[int]]] = []

    def new_state(self) -> int:
        self.edges.append({})
        return len(self.edges) - 1

    def add_edge(self, src: int, sym: str, dst: int) -> None:
        self.edges[src].setdefault(sym, set()).add(dst)

    def add_char_set(self, chars: Sequence[str]) -> Tuple[int, int]:
        s = self.new_state()
        e = self.new_state()
        for ch in chars:
            self.add_edge(s, ch, e)
        return s, e

    def literal(self, text: str) -> Tuple[int, int]:
        if not text:
            s = self.new_state()
            return s, s
        s = self.new_state()
        cur = s
        for ch in text:
            nxt = self.new_state()
            self.add_edge(cur, ch, nxt)
            cur = nxt
        return s, cur

    def concat(self, frags: Sequence[Tuple[int, int]]) -> Tuple[int, int]:
        if not frags:
            s = self.new_state()
            return s, s
        s, prev_end = frags[0]
        for fs, fe in frags[1:]:
            self.add_edge(prev_end, EPSILON, fs)
            prev_end = fe
        return s, prev_end

    def alternate(self, frags: Sequence[Tuple[int, int]]) -> Tuple[int, int]:
        s = self.new_state()
        e = self.new_state()
        for fs, fe in frags:
            self.add_edge(s, EPSILON, fs)
            self.add_edge(fe, EPSILON, e)
        return s, e

    def optional(self, frag: Tuple[int, int]) -> Tuple[int, int]:
        s = self.new_state()
        e = self.new_state()
        self.add_edge(s, EPSILON, frag[0])
        self.add_edge(s, EPSILON, e)
        self.add_edge(frag[1], EPSILON, e)
        return s, e

    def star(self, frag: Tuple[int, int]) -> Tuple[int, int]:
        s = self.new_state()
        e = self.new_state()
        self.add_edge(s, EPSILON, frag[0])
        self.add_edge(s, EPSILON, e)
        self.add_edge(frag[1], EPSILON, frag[0])
        self.add_edge(frag[1], EPSILON, e)
        return s, e

    def plus(self, frag: Tuple[int, int]) -> Tuple[int, int]:
        s = self.new_state()
        e = self.new_state()
        self.add_edge(s, EPSILON, frag[0])
        self.add_edge(frag[1], EPSILON, frag[0])
        self.add_edge(frag[1], EPSILON, e)
        return s, e


def _optional_ws(nfa: _NFABuilder) -> Tuple[int, int]:
    return nfa.star(nfa.add_char_set(WS_CHARS))


def _expand_char_class(content: str) -> List[str]:
    if not content:
        raise GrammarCompilerError("Empty character class [] in pattern.")
    negated = content.startswith("^")
    body = content[1:] if negated else content
    chars: Set[str] = set()
    i = 0
    while i < len(body):
        if i + 2 < len(body) and body[i + 1] == "-":
            lo, hi = ord(body[i]), ord(body[i + 2])
            if lo > hi:
                raise GrammarCompilerError(f"Invalid range {body[i:i+3]!r} in character class.")
            for code in range(lo, hi + 1):
                chars.add(chr(code))
            i += 3
        elif body[i] == "\\" and i + 1 < len(body):
            esc = body[i + 1]
            if esc == "d":
                chars.update(DIGIT_CHARS)
            elif esc == "w":
                chars.update(WORD_CHARS)
            else:
                chars.add(esc)
            i += 2
        else:
            chars.add(body[i])
            i += 1
    if negated:
        allowed = [c for c in STRING_BODY_CHARS if c not in chars]
        return allowed
    return sorted(c for c in chars if c in STRING_BODY_CHARS)


def _compile_regex_subset(nfa: _NFABuilder, pattern: str) -> Tuple[int, int]:
    """Compile a character-class/literal/group regex subset (anchors ^/$ stripped)."""
    pat = pattern
    if pat.startswith("^"):
        pat = pat[1:]
    if pat.endswith("$"):
        pat = pat[:-1]
    if not pat:
        return nfa.literal("")

    def parse_alt(idx: int) -> Tuple[Tuple[int, int], int]:
        branches: List[Tuple[int, int]] = []
        frag, idx = parse_seq(idx)
        branches.append(frag)
        while idx < len(pat) and pat[idx] == "|":
            idx += 1
            frag2, idx = parse_seq(idx)
            branches.append(frag2)
        return (branches[0] if len(branches) == 1 else nfa.alternate(branches)), idx

    def parse_seq(idx: int) -> Tuple[Tuple[int, int], int]:
        items: List[Tuple[int, int]] = []
        while idx < len(pat) and pat[idx] not in (")", "|"):
            atom, idx = parse_atom(idx)
            if idx < len(pat) and pat[idx] in ("*", "+", "?"):
                q = pat[idx]
                idx += 1
                if q == "*":
                    atom = nfa.star(atom)
                elif q == "+":
                    atom = nfa.plus(atom)
                else:
                    atom = nfa.optional(atom)
            items.append(atom)
        return nfa.concat(items), idx

    def parse_atom(idx: int) -> Tuple[Tuple[int, int], int]:
        ch = pat[idx]
        if ch == "(":
            inner, nxt = parse_alt(idx + 1)
            if nxt >= len(pat) or pat[nxt] != ")":
                raise GrammarCompilerError(f"Unclosed group in regex pattern {pattern!r}.")
            return inner, nxt + 1
        if ch == "[":
            end = pat.find("]", idx + 1)
            if end == -1:
                raise GrammarCompilerError(f"Unclosed character class in regex pattern {pattern!r}.")
            chars = _expand_char_class(pat[idx + 1 : end])
            return nfa.add_char_set(chars), end + 1
        if ch == "\\":
            if idx + 1 >= len(pat):
                raise GrammarCompilerError(f"Trailing backslash in pattern {pattern!r}.")
            esc = pat[idx + 1]
            if esc == "d":
                return nfa.add_char_set(DIGIT_CHARS), idx + 2
            if esc == "w":
                return nfa.add_char_set(WORD_CHARS), idx + 2
            if esc == "s":
                return nfa.add_char_set([" "]), idx + 2
            return nfa.literal(esc), idx + 2
        if ch == ".":
            return nfa.add_char_set(STRING_BODY_CHARS), idx + 1
        return nfa.literal(ch), idx + 1

    frag, end_idx = parse_alt(0)
    if end_idx != len(pat):
        raise GrammarCompilerError(f"Unexpected token at position {end_idx} in pattern {pattern!r}.")
    return frag


def _compile_schema_node(nfa: _NFABuilder, schema: Dict[str, Any]) -> Tuple[int, int]:
    if not isinstance(schema, dict):
        raise GrammarCompilerError("Schema node must be a dict.")

    if "enum" in schema:
        enum_vals = schema["enum"]
        if not isinstance(enum_vals, list) or not enum_vals:
            raise GrammarCompilerError("'enum' must be a non-empty list.")
        return nfa.alternate([nfa.literal(json.dumps(v)) for v in enum_vals])

    stype = schema.get("type")
    if stype == "boolean":
        return nfa.alternate([nfa.literal("true"), nfa.literal("false")])
    if stype == "null":
        return nfa.literal("null")
    if stype == "integer":
        sign = nfa.optional(nfa.literal("-"))
        zero = nfa.literal("0")
        pos = nfa.concat([nfa.add_char_set(NONZERO_DIGIT_CHARS), nfa.star(nfa.add_char_set(DIGIT_CHARS))])
        return nfa.concat([sign, nfa.alternate([zero, pos])])
    if stype == "number":
        sign = nfa.optional(nfa.literal("-"))
        zero = nfa.literal("0")
        pos = nfa.concat([nfa.add_char_set(NONZERO_DIGIT_CHARS), nfa.star(nfa.add_char_set(DIGIT_CHARS))])
        int_part = nfa.alternate([zero, pos])
        frac_part = nfa.optional(nfa.concat([nfa.literal("."), nfa.plus(nfa.add_char_set(DIGIT_CHARS))]))
        return nfa.concat([sign, int_part, frac_part])
    if stype == "string":
        q1 = nfa.literal('"')
        q2 = nfa.literal('"')
        if "pattern" in schema:
            body = _compile_regex_subset(nfa, str(schema["pattern"]))
        else:
            min_len = int(schema.get("minLength", 0))
            max_len = schema.get("maxLength")
            if min_len < 0 or (max_len is not None and int(max_len) < min_len):
                raise GrammarCompilerError("Invalid string minLength/maxLength bounds.")
            parts: List[Tuple[int, int]] = [nfa.add_char_set(STRING_BODY_CHARS) for _ in range(min_len)]
            if max_len is not None:
                for _ in range(int(max_len) - min_len):
                    parts.append(nfa.optional(nfa.add_char_set(STRING_BODY_CHARS)))
            else:
                parts.append(nfa.star(nfa.add_char_set(STRING_BODY_CHARS)))
            body = nfa.concat(parts)
        return nfa.concat([q1, body, q2])
    if stype == "array":
        items_schema = schema.get("items")
        if not isinstance(items_schema, dict):
            raise GrammarCompilerError("Array schema requires 'items' schema dict.")
        item_frag = _compile_schema_node(nfa, items_schema)
        ws1 = _optional_ws(nfa)
        ws2 = _optional_ws(nfa)
        ws3 = _optional_ws(nfa)
        comma_sep = nfa.concat([ws2, nfa.literal(","), ws3, item_frag])
        non_empty = nfa.concat([item_frag, nfa.star(comma_sep)])
        allow_empty = int(schema.get("minItems", 0)) == 0
        inner = nfa.optional(non_empty) if allow_empty else non_empty
        return nfa.concat([nfa.literal("["), ws1, inner, _optional_ws(nfa), nfa.literal("]")])
    if stype == "object":
        props = schema.get("properties")
        if not isinstance(props, dict) or not props:
            raise GrammarCompilerError("Object schema requires non-empty 'properties' dict.")
        required = set(schema.get("required", []))
        unknown_req = required - set(props.keys())
        if unknown_req:
            raise GrammarCompilerError(f"Required keys missing from properties: {sorted(unknown_req)}")

        # Build canonical-order property sequence supporting optional properties.
        prop_names = list(props.keys())
        if not required:
            required = set(prop_names)
        # Compile key-value fragments
        frags: List[Tuple[int, int]] = [nfa.literal("{"), _optional_ws(nfa)]
        first_required_seen = False
        for name in prop_names:
            val_frag = _compile_schema_node(nfa, props[name])
            kv_frag = nfa.concat([nfa.literal(json.dumps(name)), _optional_ws(nfa), nfa.literal(":"), _optional_ws(nfa), val_frag])
            if name in required:
                if first_required_seen:
                    frags.append(nfa.concat([_optional_ws(nfa), nfa.literal(","), _optional_ws(nfa), kv_frag]))
                else:
                    frags.append(kv_frag)
                    first_required_seen = True
            else:
                if first_required_seen:
                    opt_kv = nfa.optional(nfa.concat([_optional_ws(nfa), nfa.literal(","), _optional_ws(nfa), kv_frag]))
                else:
                    opt_kv = nfa.optional(kv_frag)
                frags.append(opt_kv)
        frags.extend([_optional_ws(nfa), nfa.literal("}")])
        return nfa.concat(frags)

    raise GrammarCompilerError(f"Unsupported schema type: {stype!r}")


def _epsilon_closure(nfa: _NFABuilder, states: FrozenSet[int]) -> FrozenSet[int]:
    closure = set(states)
    stack = list(states)
    while stack:
        st = stack.pop()
        for nxt in nfa.edges[st].get(EPSILON, ()):
            if nxt not in closure:
                closure.add(nxt)
                stack.append(nxt)
    return frozenset(closure)


def compile_schema_to_dfa(schema: Dict[str, Any]) -> CompiledDFA:
    """Compile a JSON Schema subset into a deterministic finite automaton."""
    if not isinstance(schema, dict):
        raise GrammarCompilerError("schema must be a dictionary.")
    nfa = _NFABuilder()
    nfa_start, nfa_accept = _compile_schema_node(nfa, schema)

    start_set = _epsilon_closure(nfa, frozenset([nfa_start]))
    state_ids: Dict[FrozenSet[int], int] = {start_set: 0}
    queue: List[FrozenSet[int]] = [start_set]
    transitions: Dict[int, Dict[str, int]] = {}
    accepting: Set[int] = set()

    while queue:
        cur_set = queue.pop(0)
        cur_id = state_ids[cur_set]
        if nfa_accept in cur_set:
            accepting.add(cur_id)

        symbol_targets: Dict[str, Set[int]] = {}
        for nfa_st in cur_set:
            for sym, dsts in nfa.edges[nfa_st].items():
                if sym == EPSILON:
                    continue
                symbol_targets.setdefault(sym, set()).update(dsts)

        cur_trans: Dict[str, int] = {}
        for sym, dsts in symbol_targets.items():
            target_set = _epsilon_closure(nfa, frozenset(dsts))
            if target_set not in state_ids:
                if len(state_ids) >= MAX_DFA_STATES:
                    raise GrammarCompilerError("Compiled DFA exceeded maximum state limit.")
                state_ids[target_set] = len(state_ids)
                queue.append(target_set)
            cur_trans[sym] = state_ids[target_set]
        transitions[cur_id] = cur_trans

    return CompiledDFA(
        start_state=0,
        accepting_states=frozenset(accepting),
        transitions=transitions,
        num_states=len(state_ids),
        schema_summary=str(schema.get("type", "enum")),
    )


def _step_dfa(dfa: CompiledDFA, state: int, text: str) -> Tuple[Optional[int], Optional[int]]:
    cur = state
    for idx, ch in enumerate(text):
        nxt = dfa.transitions.get(cur, {}).get(ch)
        if nxt is None:
            return None, idx
        cur = nxt
    return cur, None


def validate_prefix(dfa: CompiledDFA, prefix: str) -> SimulationResult:
    """Validate whether a partial string is a valid prefix in the compiled DFA."""
    if not isinstance(prefix, str):
        raise GrammarCompilerError("prefix must be a string.")
    final_st, err_idx = _step_dfa(dfa, dfa.start_state, prefix)
    if final_st is None:
        return SimulationResult(
            valid_prefix=False,
            accepted=False,
            final_state=None,
            consumed_chars=err_idx if err_idx is not None else 0,
            error_index=err_idx,
        )
    next_chars = tuple(sorted(dfa.transitions.get(final_st, {}).keys())[:10])
    return SimulationResult(
        valid_prefix=True,
        accepted=final_st in dfa.accepting_states,
        final_state=final_st,
        consumed_chars=len(prefix),
        error_index=None,
        expected_next_sample=next_chars,
    )


def validate_full(dfa: CompiledDFA, text: str) -> SimulationResult:
    """Validate whether a complete string is accepted by the compiled DFA."""
    return validate_prefix(dfa, text)


def allowed_next_tokens(dfa: CompiledDFA, state_id: int, vocabulary: Sequence[str]) -> List[str]:
    """Return the subset of vocabulary tokens that remain valid from state_id."""
    if state_id not in dfa.transitions:
        raise GrammarCompilerError(f"Unknown DFA state id: {state_id}")
    allowed: List[str] = []
    for tok in vocabulary:
        if not isinstance(tok, str) or not tok:
            continue
        nxt, _ = _step_dfa(dfa, state_id, tok)
        if nxt is not None:
            allowed.append(tok)
    return allowed

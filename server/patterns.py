"""
The app's own pattern parser (lib.js) and converter rules (convert-prompt.js),
run from Python in an embedded JS engine, so there is only one copy of each.
"""
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import quickjs

ROOT = Path(__file__).resolve().parent.parent

# A few characters can ask for a billion stitches ("1-999999999: 6 sc").
MEMORY_LIMIT_BYTES = 64 * 1024 * 1024
TIME_LIMIT_SECONDS = 2


@dataclass
class Checked:
    errors: list[str]
    warnings: list[str]
    rows: int


def check(text: str) -> Checked:
    # One context per call: they can't be shared between threads.
    js = quickjs.Context()
    js.set_memory_limit(MEMORY_LIMIT_BYTES)
    js.set_time_limit(TIME_LIMIT_SECONDS)
    js.eval((ROOT / "lib.js").read_text(encoding="utf-8"))
    parse = js.eval(
        """(text) => {
          const p = Crochet.parsePattern(text);
          return JSON.stringify({ errors: p.errors, warnings: p.warnings, rows: p.rows.length });
        }"""
    )
    try:
        parsed = json.loads(parse(text))
    except quickjs.JSException:
        return Checked(["The pattern is too large to load. Check for a mistyped row range, "
                        "stitch count or repeat."], [], 0)
    errors = [f"line {e['line']}: {e['message']} (in: {e['raw'].strip()})" for e in parsed["errors"]]
    if not errors and not parsed["rows"]:
        errors = ["The pattern has no rows."]
    return Checked(errors, [f"line {w['line']}: {w['message']}" for w in parsed["warnings"]], parsed["rows"])


@lru_cache
def syntax_guide() -> str:
    js = quickjs.Context()
    js.eval("var window = {};")
    js.eval((ROOT / "convert-prompt.js").read_text(encoding="utf-8"))
    prompt = js.eval("window.CONVERT_PROMPT")
    # The prompt ends by introducing the pasted pattern; here there isn't one.
    return prompt[:prompt.rindex("Now convert the user's pattern")].rstrip("=\n ")

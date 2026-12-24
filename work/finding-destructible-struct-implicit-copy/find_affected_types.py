#!/usr/bin/env python3
"""List types that lose implicit duplication in 0.40.0: a `Destructible` impl and only scalar / String / ConstArc
fields. Usage: find_affected_types.py DIR... (scans *.drift, and Drift source embedded in *.py).

A text scan, for planning only: it finds the types, not the bare reads, and does not follow a field whose type is
another derived ConstShare struct. Building with 0.40.0 is the authority; it reports each read as
"cannot copy 'x': type 'T' is not Copy (use move x)"."""
import re
import sys
from pathlib import Path

VALUE_TYPES = {"Int", "Uint", "Uint64", "Bool", "Float", "Byte", "String"}
IMPL = re.compile(r"implement(?:<[^>]*>)?\s+[\w.]*Destructible for\s+(?:[\w.]+\.)?(\w+)")


def affected(text: str):
	text = text.replace("\\t", "\t").replace("{{", "{").replace("}}", "}")
	for name in sorted(set(IMPL.findall(text))):
		for m in re.finditer(r"(struct|variant)\s+" + name + r"\b[^{;]*\{([^}]*)\}", text):
			body = re.sub(r"//.*", "", m[2])
			types = re.findall(r":\s*([\w.]+(?:<[^,}]*>)?|&[^,}]*)", body)
			if types and all(t in VALUE_TYPES or "ConstArc<" in t for t in types):
				yield m[1], name, types


for root in sys.argv[1:]:
	for path in sorted(p for ext in ("*.drift", "*.py") for p in Path(root).rglob(ext)):
		for kind, name, types in affected(path.read_text(encoding="utf-8", errors="replace")):
			print(f"{path}: {kind} {name} {{{', '.join(types)}}}")

#!/usr/bin/env python3
"""Check PR-changed C/H lines for usage of deprecated functions.

Catches both:
  1. Compiler deprecation warnings (-Wdeprecated-declarations) from a build log.
  2. Functions/macros marked deprecated in headers via Doxygen (\\deprecated,
     @deprecated) or compiler attributes (attribute_deprecated,
     __attribute__((deprecated))).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

C_EXTENSIONS = {".c", ".h"}
C_KEYWORDS = {
    "auto",
    "break",
    "case",
    "char",
    "const",
    "continue",
    "default",
    "do",
    "double",
    "else",
    "enum",
    "extern",
    "float",
    "for",
    "goto",
    "if",
    "inline",
    "int",
    "long",
    "register",
    "restrict",
    "return",
    "short",
    "signed",
    "sizeof",
    "static",
    "struct",
    "switch",
    "typedef",
    "typeof",
    "union",
    "unsigned",
    "void",
    "volatile",
    "while",
    "__attribute__",
    "__typeof__",
    "__extension__",
}

DOXYGEN_DEPRECATED_RE = re.compile(
    r"[\\@]deprecated\b([^\n*]*)", re.IGNORECASE
)
ATTR_DEPRECATED_RE = re.compile(
    r"\battribute_deprecated\b|__attribute__\s*\(\s*\([^)]*\b(?:__)?deprecated(?:__)?\b[^)]*\)\s*\)"
)
COMPILER_WARN_RE = re.compile(
    r"^(?P<file>[^:\s][^:]*):(?P<line>\d+):(?:\d+:)?\s*"
    r"(?:warning|error):\s*(?P<msg>.*(?:\[-W(?:error=)?deprecated-declarations\]|is deprecated).*)$"
)
QUOTED_FUNC_RE = re.compile(r"['`‘]([A-Za-z_]\w*)['`’]\s+is deprecated")


@dataclass
class DeprecatedSymbol:
    name: str
    header: str
    line: int
    reason: str
    source: str  # "doxygen" or "attribute"


@dataclass
class Violation:
    file: str
    line: int
    symbol: Optional[str]
    source: str  # "compiler" or "header"
    message: str


def parse_diff_changed_lines(diff_text: str) -> Dict[str, Set[int]]:
    """Parse `git diff -U0` output and return {repo_rel_path: {added/modified line numbers}}."""
    changed: Dict[str, Set[int]] = {}
    current_file: Optional[str] = None
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip()
            if path == "/dev/null":
                current_file = None
                continue
            if path.startswith("b/"):
                path = path[2:]
            if Path(path).suffix in C_EXTENSIONS:
                current_file = path
            else:
                current_file = None
        elif current_file and line.startswith("@@ "):
            m = hunk_re.match(line)
            if not m:
                continue
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            if count > 0:
                changed.setdefault(current_file, set()).update(
                    range(start, start + count)
                )
    return changed


def get_changed_lines_from_git(
    repo_root: Path, base_ref: str, head_ref: str
) -> Dict[str, Set[int]]:
    git_base = ["git", "-c", "safe.directory=*", "-C", str(repo_root)]
    cmd = [*git_base, "diff", "-U0", f"{base_ref}...{head_ref}"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        # Fallback to two-dot diff if merge-base is unavailable
        cmd = [*git_base, "diff", "-U0", base_ref, head_ref]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(
                f"git diff failed ({proc.returncode}): {proc.stderr.strip()}"
            )
    return parse_diff_changed_lines(proc.stdout)


def strip_comments_and_strings_per_line(source: str) -> List[str]:
    """Return code lines with C comments and string/char literals blanked out, preserving line count."""
    out: List[str] = []
    cur: List[str] = []
    i = 0
    n = len(source)
    in_block_comment = False
    in_string: Optional[str] = None

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                cur.append("  ")
                i += 2
            elif ch == "\n":
                out.append("".join(cur))
                cur = []
                i += 1
            else:
                cur.append(" ")
                i += 1
            continue

        if in_string is not None:
            if ch == "\\" and nxt:
                if nxt == "\n":
                    out.append("".join(cur))
                    cur = []
                else:
                    cur.append("  ")
                i += 2
            elif ch == in_string:
                in_string = None
                cur.append(" ")
                i += 1
            elif ch == "\n":
                in_string = None
                out.append("".join(cur))
                cur = []
                i += 1
            else:
                cur.append(" ")
                i += 1
            continue

        if ch == "/" and nxt == "*":
            in_block_comment = True
            cur.append("  ")
            i += 2
        elif ch == "/" and nxt == "/":
            # Skip to end of line
            while i < n and source[i] != "\n":
                cur.append(" ")
                i += 1
        elif ch in ('"', "'"):
            in_string = ch
            cur.append(" ")
            i += 1
        elif ch == "\n":
            out.append("".join(cur))
            cur = []
            i += 1
        else:
            cur.append(ch)
            i += 1

    out.append("".join(cur))
    return out


def extract_func_name_from_decl(decl: str) -> Optional[str]:
    """Extract a C function or function-like macro name from a top-level declaration."""
    stripped = decl.strip()
    if not stripped:
        return None

    # Function-like macro: #define FOO(x, y) ...
    macro_m = re.match(r"^#\s*define\s+([A-Za-z_]\w*)\(", stripped)
    if macro_m:
        name = macro_m.group(1)
        return None if name in C_KEYWORDS else name

    # Skip other preprocessor directives, typedefs, struct/enum/union definitions
    if stripped.startswith("#"):
        return None
    if re.match(r"^(?:typedef|struct|enum|union)\b[^{;(]*\{", stripped):
        return None
    if re.match(r"^typedef\b", stripped):
        return None

    # Remove __attribute__((...)) blocks before finding the function parameter list
    cleaned = re.sub(r"__attribute__\s*\(\s*\([^)]*\)\s*\)", " ", stripped)
    # Remove Asterisk attribute_* macros
    cleaned = re.sub(r"\battribute_\w+(?:\s*\([^)]*\))?", " ", cleaned)

    # Function declaration/definition: <return type> <name> ( <params> ) ...
    # Avoid function pointers like `int (*fp)(...)` by ensuring '(' is not preceded by ')'
    paren_idx = cleaned.find("(")
    if paren_idx == -1:
        return None

    prefix = cleaned[:paren_idx].rstrip()
    if not prefix or prefix.endswith(")"):
        return None

    # Must have at least a return type + identifier (or macro return type + identifier)
    tokens = re.findall(r"[A-Za-z_]\w*|\*", prefix)
    if len(tokens) < 2:
        return None

    candidate = tokens[-1]
    if candidate == "*" or candidate in C_KEYWORDS:
        return None
    return candidate


def scan_header_file(path: Path) -> Dict[str, DeprecatedSymbol]:
    """Scan a single C header file for Doxygen- or attribute-deprecated functions."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}

    if "deprecat" not in text.lower():
        return {}

    symbols: Dict[str, DeprecatedSymbol] = {}

    # Tokenize into block comments, line comments, strings, preprocessor lines, and code
    # while tracking top-level brace depth and line numbers.
    n = len(text)
    i = 0
    line_no = 1
    brace_depth = 0
    pending_doxygen: Optional[Tuple[int, str]] = None
    stmt_buf: List[str] = []
    stmt_start_line = 1

    def flush_statement() -> None:
        nonlocal pending_doxygen, stmt_buf
        stmt = "".join(stmt_buf).strip()
        stmt_buf = []
        if not stmt:
            return
        has_attr = bool(ATTR_DEPRECATED_RE.search(stmt))
        if not pending_doxygen and not has_attr:
            return

        name = extract_func_name_from_decl(stmt)
        if name:
            if pending_doxygen:
                reason = pending_doxygen[1] or "marked \\deprecated in header"
                source = "doxygen"
                decl_line = stmt_start_line
            else:
                reason = "marked with deprecated attribute in header"
                source = "attribute"
                decl_line = stmt_start_line
            symbols.setdefault(
                name,
                DeprecatedSymbol(
                    name=name,
                    header=str(path),
                    line=decl_line,
                    reason=reason,
                    source=source,
                ),
            )
        pending_doxygen = None

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        # Block comment
        if ch == "/" and nxt == "*":
            start = i
            start_line = line_no
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                if text[i] == "\n":
                    line_no += 1
                i += 1
            if i < n:
                i += 2
            comment = text[start:i]
            if brace_depth == 0:
                m = DOXYGEN_DEPRECATED_RE.search(comment)
                if m:
                    reason = m.group(1).strip().rstrip("*/").strip()
                    pending_doxygen = (start_line, reason)
            continue

        # Line comment
        if ch == "/" and nxt == "/":
            start = i
            start_line = line_no
            while i < n and text[i] != "\n":
                i += 1
            comment = text[start:i]
            if brace_depth == 0:
                m = DOXYGEN_DEPRECATED_RE.search(comment)
                if m:
                    reason = m.group(1).strip()
                    pending_doxygen = (start_line, reason)
            continue

        # String / char literal
        if ch in ('"', "'"):
            quote = ch
            stmt_buf.append(ch)
            i += 1
            while i < n:
                c = text[i]
                stmt_buf.append(c)
                if c == "\\" and i + 1 < n:
                    if text[i + 1] == "\n":
                        line_no += 1
                    stmt_buf.append(text[i + 1])
                    i += 2
                    continue
                if c == "\n":
                    line_no += 1
                i += 1
                if c == quote:
                    break
            continue

        # Preprocessor directive at start of line
        if ch == "#" and brace_depth == 0 and (i == 0 or text[i - 1] == "\n"):
            flush_statement()
            pp_start_line = line_no
            pp_buf: List[str] = []
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n and text[i + 1] == "\n":
                    pp_buf.append(" ")
                    line_no += 1
                    i += 2
                    continue
                if c == "\n":
                    break
                pp_buf.append(c)
                i += 1
            pp_line = "".join(pp_buf).strip()
            if pp_line.startswith("#define") or re.match(r"^#\s*define\b", pp_line):
                stmt_start_line = pp_start_line
                stmt_buf = [pp_line]
                flush_statement()
            else:
                # Directives like #ifdef/#endif don't necessarily invalidate a preceding comment
                pass
            continue

        if ch == "\n":
            line_no += 1
            if stmt_buf:
                stmt_buf.append(" ")
            i += 1
            continue

        if ch == "{":
            if brace_depth == 0:
                stmt_preview = "".join(stmt_buf).strip()
                if re.match(r'^extern\s+"C"\s*$', stmt_preview):
                    # Stay at top-level depth inside `extern "C" { ... }`
                    stmt_buf = []
                    i += 1
                    continue
                # Function body or struct/enum body starting; check the header before '{'
                flush_statement()
                pending_doxygen = None
            brace_depth += 1
            i += 1
            continue

        if ch == "}":
            if brace_depth > 0:
                brace_depth -= 1
            i += 1
            continue

        if ch == ";" and brace_depth == 0:
            flush_statement()
            i += 1
            continue

        if brace_depth == 0:
            if not stmt_buf and not ch.isspace():
                stmt_start_line = line_no
            if stmt_buf or not ch.isspace():
                stmt_buf.append(ch)
        i += 1

    if brace_depth == 0:
        flush_statement()

    return symbols


def collect_deprecated_headers(header_dirs: Iterable[Path]) -> Dict[str, DeprecatedSymbol]:
    """Scan all .h files under the given directories."""
    all_symbols: Dict[str, DeprecatedSymbol] = {}
    seen_files: Set[Path] = set()

    for root in header_dirs:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.h")):
            resolved = path.resolve()
            if resolved in seen_files:
                continue
            seen_files.add(resolved)
            found = scan_header_file(path)
            for name, sym in found.items():
                all_symbols.setdefault(name, sym)

    return all_symbols


def normalize_compiler_path(
    raw_path: str, changed_files: Set[str]
) -> Optional[str]:
    """Map a compiler diagnostic file path to a repo-relative path in changed_files."""
    cleaned = raw_path.replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if cleaned in changed_files:
        return cleaned

    # Match by trailing repo-relative path (e.g. /asl3-asterisk/.../apps/app_rpt.c -> apps/app_rpt.c)
    for rel in changed_files:
        if cleaned.endswith("/" + rel):
            return rel
    return None


def check_build_log(
    build_log: Path, changed_lines: Dict[str, Set[int]]
) -> List[Violation]:
    """Find compiler -Wdeprecated-declarations warnings on PR-changed lines."""
    if not build_log.exists():
        return []

    changed_files = set(changed_lines.keys())
    violations: List[Violation] = []
    seen: Set[Tuple[str, int, str]] = set()

    for raw_line in build_log.read_text(encoding="utf-8", errors="ignore").splitlines():
        m = COMPILER_WARN_RE.match(raw_line.strip())
        if not m:
            continue
        rel = normalize_compiler_path(m.group("file"), changed_files)
        if not rel:
            continue
        line_no = int(m.group("line"))
        if line_no not in changed_lines.get(rel, set()):
            continue

        msg = m.group("msg").strip()
        func_m = QUOTED_FUNC_RE.search(msg)
        symbol = func_m.group(1) if func_m else None
        key = (rel, line_no, msg)
        if key in seen:
            continue
        seen.add(key)
        violations.append(
            Violation(
                file=rel,
                line=line_no,
                symbol=symbol,
                source="compiler",
                message=f"Compiler deprecation warning: {msg}",
            )
        )

    return violations


def check_changed_lines_against_headers(
    repo_root: Path,
    changed_lines: Dict[str, Set[int]],
    deprecated_symbols: Dict[str, DeprecatedSymbol],
    existing_violations: List[Violation],
) -> List[Violation]:
    """Scan PR-changed lines for calls to header-deprecated functions."""
    if not deprecated_symbols:
        return []

    already_reported: Set[Tuple[str, int, Optional[str]]] = {
        (v.file, v.line, v.symbol) for v in existing_violations
    }

    # Build a single combined regex for fast scanning
    names_pattern = "|".join(
        re.escape(name) for name in sorted(deprecated_symbols.keys(), key=len, reverse=True)
    )
    call_re = re.compile(rf"(?<![.\w])(?<!->)\b({names_pattern})\s*\(")

    violations: List[Violation] = []

    for rel, lines in sorted(changed_lines.items()):
        file_path = repo_root / rel
        if not file_path.exists():
            continue
        source = file_path.read_text(encoding="utf-8", errors="ignore")
        stripped_lines = strip_comments_and_strings_per_line(source)
        resolved_file = str(file_path.resolve())

        for line_no in sorted(lines):
            if line_no < 1 or line_no > len(stripped_lines):
                continue
            code_line = stripped_lines[line_no - 1]
            if not code_line.strip():
                continue

            for m in call_re.finditer(code_line):
                func_name = m.group(1)
                sym = deprecated_symbols[func_name]

                # Don't flag the declaration itself inside its own header
                if Path(sym.header).resolve() == Path(resolved_file):
                    continue

                if (rel, line_no, func_name) in already_reported:
                    continue
                already_reported.add((rel, line_no, func_name))

                header_display = sym.header
                try:
                    header_display = str(Path(sym.header).relative_to(repo_root))
                except ValueError:
                    pass

                reason_suffix = f" ({sym.reason})" if sym.reason else ""
                violations.append(
                    Violation(
                        file=rel,
                        line=line_no,
                        symbol=func_name,
                        source="header",
                        message=(
                            f"Call to deprecated function '{func_name}' "
                            f"[declared deprecated in {header_display}:{sym.line}]{reason_suffix}"
                        ),
                    )
                )

    return violations


def emit_github_annotation(v: Violation) -> None:
    msg = v.message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::error file={v.file},line={v.line},title=Deprecated function usage::{msg}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check PR-changed C/H lines for deprecated function usage."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path.cwd(),
        help="Path to the git repository root (default: cwd).",
    )
    parser.add_argument(
        "--base",
        default="origin/master",
        help="Base git ref/SHA for PR diff (default: origin/master).",
    )
    parser.add_argument(
        "--head",
        default="HEAD",
        help="Head git ref/SHA for PR diff (default: HEAD).",
    )
    parser.add_argument(
        "--diff-file",
        type=Path,
        help="Read unified diff (-U0) from a file instead of running git diff.",
    )
    parser.add_argument(
        "--has-c-changes",
        action="store_true",
        help="Exit 0 if any C/H lines changed, 2 if none changed (for skipping CI build).",
    )
    parser.add_argument(
        "--build-log",
        type=Path,
        help="Path to compiler build log to check for -Wdeprecated-declarations warnings.",
    )
    parser.add_argument(
        "--header-dir",
        action="append",
        type=Path,
        default=[],
        help="Directory to scan for .h files with deprecated declarations (repeatable).",
    )
    parser.add_argument(
        "--list-deprecated",
        action="store_true",
        help="List all deprecated functions discovered in --header-dir and exit.",
    )
    args = parser.parse_args(argv)

    if args.list_deprecated:
        syms = collect_deprecated_headers(args.header_dir)
        for name in sorted(syms):
            s = syms[name]
            print(f"{name}\t[{s.source}]\t{s.header}:{s.line}\t{s.reason}")
        print(f"Total: {len(syms)} deprecated functions/macros", file=sys.stderr)
        return 0

    if args.diff_file:
        changed_lines = parse_diff_changed_lines(
            args.diff_file.read_text(encoding="utf-8", errors="ignore")
        )
    else:
        changed_lines = get_changed_lines_from_git(args.repo_root, args.base, args.head)

    total_changed_lines = sum(len(v) for v in changed_lines.values())

    if args.has_c_changes:
        if total_changed_lines == 0:
            print("No changed C/H lines found in diff.")
            return 2
        print(
            f"Found {total_changed_lines} changed C/H line(s) across "
            f"{len(changed_lines)} file(s)."
        )
        return 0

    if total_changed_lines == 0:
        print("No changed C/H lines to check.")
        return 0

    violations: List[Violation] = []

    if args.build_log:
        compiler_violations = check_build_log(args.build_log, changed_lines)
        violations.extend(compiler_violations)
        print(
            f"Compiler log check: {len(compiler_violations)} deprecation warning(s) "
            f"on changed lines."
        )

    if args.header_dir:
        deprecated_symbols = collect_deprecated_headers(args.header_dir)
        header_violations = check_changed_lines_against_headers(
            args.repo_root, changed_lines, deprecated_symbols, violations
        )
        violations.extend(header_violations)
        print(
            f"Header scan: indexed {len(deprecated_symbols)} deprecated function(s); "
            f"found {len(header_violations)} usage(s) on changed lines."
        )

    if not violations:
        print("PASS: No deprecated function usage found on changed lines.")
        return 0

    in_gha = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    print(f"\nFAIL: Found {len(violations)} deprecated function usage(s) on changed lines:")
    for v in sorted(violations, key=lambda x: (x.file, x.line)):
        print(f"  {v.file}:{v.line}: {v.message}")
        if in_gha:
            emit_github_annotation(v)

    return 1


if __name__ == "__main__":
    sys.exit(main())

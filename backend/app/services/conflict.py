"""Merge-conflict prediction via AST overlap analysis (Tree-sitter).

Two branches are compared against their merge-base: for every file
changed on *both* sides, Tree-sitter extracts the named symbols
(functions, classes, methods) and each side's changed lines are mapped
to the symbols they touch. Symbols touched on both sides are the ones
a merge will fight over.
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from git import Repo
from git.exc import GitCommandError, InvalidGitRepositoryError, NoSuchPathError

#: extension -> (grammar package, language factory attr)
_LANGS = {
    ".py": ("tree_sitter_python", "language"),
    ".js": ("tree_sitter_javascript", "language"),
    ".jsx": ("tree_sitter_javascript", "language"),
    ".mjs": ("tree_sitter_javascript", "language"),
    ".cjs": ("tree_sitter_javascript", "language"),
    ".ts": ("tree_sitter_typescript", "language_typescript"),
    ".mts": ("tree_sitter_typescript", "language_typescript"),
    ".cts": ("tree_sitter_typescript", "language_typescript"),
    ".tsx": ("tree_sitter_typescript", "language_tsx"),
}

#: AST node types that introduce a named symbol.
_SYMBOL_NODES = {
    "function_definition",  # python
    "class_definition",  # python
    "function_declaration",  # js/ts
    "class_declaration",  # js/ts
    "method_definition",  # js/ts
    "interface_declaration",  # ts
}

_NAME_NODES = {
    "identifier",
    "property_identifier",
    "private_property_identifier",
    "type_identifier",
}

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

#: Characters git itself forbids in refs (git-check-ref-format).
_REF_FORBIDDEN = set(" ~^:?*[" + "\\")


def _validate_ref(name: str, ref: str) -> None:
    """Reject refs that are empty, option-like, or can't be real git refs.

    predict_conflict passes refs to `git rev-parse --verify` as plain
    arguments; a value starting with '-' would be parsed as a git option
    instead of a ref, so fail fast with a clear error.
    """
    if (not ref or ref.startswith("-") or ref != ref.strip()
            or any(c in _REF_FORBIDDEN for c in ref)):
        raise ValueError(f"invalid ref {name!r}: {ref!r}")

_parsers: dict[str, object] = {}


@dataclass
class Symbol:
    name: str  # qualified, e.g. "Handler.handle"
    kind: str  # function | method | class | interface
    start_line: int  # 1-based, inclusive
    end_line: int


@dataclass
class FileOverlap:
    path: str
    symbols: list[str]
    shared_lines: int


@dataclass
class ConflictPrediction:
    base: str
    head: str
    probability: float  # 0.0 - 1.0
    overlapping_symbols: list[str]  # "path:Symbol"
    explanation: str
    overlapping_files: list[FileOverlap] = field(default_factory=list)


def _parser_for(path: str):
    """Tree-sitter parser for a file, or None when the language is
    unsupported or its grammar package isn't installed."""
    ext = Path(path).suffix.lower()
    if ext not in _LANGS:
        return None
    if ext not in _parsers:
        package, attr = _LANGS[ext]
        try:
            module = importlib.import_module(package)
        except ImportError:
            return None
        from tree_sitter import Language, Parser

        _parsers[ext] = Parser(Language(getattr(module, attr)()))
    return _parsers.get(ext)


def extract_symbols(source: bytes, path: str) -> list[Symbol]:
    """Named symbols in a source file. Returns [] for unsupported
    languages — overlap then falls back to shared changed lines."""
    parser = _parser_for(path)
    if parser is None:
        return []
    symbols: list[Symbol] = []

    def name_of(node) -> str | None:
        for child in node.children:
            if child.type in _NAME_NODES:
                return source[child.start_byte:child.end_byte].decode(
                    "utf-8", errors="replace")
        return None

    def walk(node, prefix: str = "", in_class: bool = False) -> None:
        if node.type in _SYMBOL_NODES:
            name = name_of(node)
            if name is None:
                return
            kind = (
                "class" if "class" in node.type
                else "method" if node.type == "method_definition" or in_class
                else "interface" if node.type == "interface_declaration"
                else "function"
            )
            qualified = f"{prefix}.{name}" if prefix else name
            symbols.append(Symbol(
                name=qualified, kind=kind,
                start_line=node.start_point[0] + 1,
                end_line=node.end_point[0] + 1,
            ))
            # Nest methods under their class; remember we're inside one
            # (tree-sitter-python uses function_definition for methods).
            walk_children = node.type in ("class_definition", "class_declaration")
            for child in node.children:
                walk(child, qualified, in_class or walk_children)
            return
        elif node.type == "variable_declarator":
            # const handler = () => {} — name the arrow/function binding,
            # don't descend into its body.
            value = next(
                (c for c in node.children
                 if c.type in ("arrow_function", "function_expression")),
                None,
            )
            ident = next(
                (c for c in node.children if c.type == "identifier"), None)
            if value is not None and ident is not None:
                name = source[ident.start_byte:ident.end_byte].decode(
                    "utf-8", errors="replace")
                symbols.append(Symbol(
                    name=f"{prefix}.{name}" if prefix else name,
                    kind="function",
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                ))
                return
        for child in node.children:
            walk(child, prefix, in_class)

    walk(parser.parse(source).root_node)
    return symbols


def changed_lines(repo: Repo, rev_a: str, rev_b: str, path: str,
                  cap: int = 50_000) -> set[int]:
    """1-based line numbers changed in `path` between two revisions
    (the + side of the diff)."""
    raw = repo.git.diff("-U0", rev_a, rev_b, "--", path)
    lines: set[int] = set()
    for line in raw.splitlines():
        match = _HUNK_RE.match(line)
        if not match:
            continue
        start, count = int(match.group(1)), int(match.group(2) or 1)
        for n in range(start, start + count):
            lines.add(n)
            if len(lines) >= cap:
                return lines
    return lines


def touched_symbols(symbols: list[Symbol], lines: set[int]) -> set[str]:
    """Names of symbols whose line range contains any changed line."""
    return {
        s.name for s in symbols
        if any(s.start_line <= n <= s.end_line for n in lines)
    }


def _blob(repo: Repo, rev: str, path: str) -> bytes | None:
    try:
        return repo.git.show(f"{rev}:{path}").encode("utf-8", "replace")
    except GitCommandError:
        return None  # file added/deleted on this side — nothing to parse


def _changed_files(repo: Repo, rev_a: str, rev_b: str) -> set[str]:
    raw = repo.git.diff("--name-only", "-z", rev_a, rev_b, "--")
    return {p for p in raw.split("\0") if p}


def _resolve_ref(repo: Repo, ref: str) -> str:
    """Resolve a branch name to a SHA.

    Ingested repos are clones: only the default branch is checked out
    locally, every other branch lives as a remote-tracking ref, and
    `rev-parse --verify <branch>` does not resolve those. Fall back to
    `origin/<branch>` so conflict prediction works on real branch names,
    not just the checked-out one.
    """
    try:
        return repo.git.rev_parse("--verify", ref).strip()
    except GitCommandError:
        return repo.git.rev_parse("--verify", f"origin/{ref}").strip()


def list_branches(repo_path: str | Path) -> tuple[list[str], str | None]:
    """Branch names conflict prediction accepts, default branch first.

    Ingested repos are clones: only the default branch is a local head,
    the rest are remote-tracking refs. Names come back the way
    _resolve_ref accepts them, plain, with no origin/ prefix.
    """
    repo = Repo(repo_path)
    names: set[str] = {head.name for head in repo.heads}
    for remote in repo.remotes:
        for ref in remote.refs:
            if ref.remote_head != "HEAD":
                names.add(ref.remote_head)
    default: str | None = None
    try:
        target = repo.git.symbolic_ref("refs/remotes/origin/HEAD").strip()
        candidate = target.rsplit("/", 1)[-1]
        if candidate in names:
            default = candidate
    except GitCommandError:
        pass
    if default is None and names:
        default = "main" if "main" in names else min(names)
    ordered = sorted(names)
    if default is not None:
        ordered.remove(default)
        ordered.insert(0, default)
    return ordered, default


def predict_conflict(repo_path: str | Path, base: str, head: str) -> ConflictPrediction:
    """Probability that merging `head` into `base` hits a conflict.

    Compares each side against the merge-base: files touched by both,
    symbols touched by both, and exact shared changed lines feed a
    saturating score p = w / (1 + w).
    """
    try:
        repo = Repo(str(repo_path))
    except (InvalidGitRepositoryError, NoSuchPathError) as exc:
        raise ValueError(f"not a git repository: {repo_path}") from exc

    _validate_ref("base", base)
    _validate_ref("head", head)
    try:
        base_sha = _resolve_ref(repo, base)
        head_sha = _resolve_ref(repo, head)
    except GitCommandError as exc:
        raise ValueError(f"unknown branch or ref: {base!r} / {head!r}") from exc

    try:
        merge_base = repo.git.merge_base(base_sha, head_sha).strip().split()[0]
    except (GitCommandError, IndexError) as exc:
        # Unrelated histories (orphan branches) have no merge-base; git
        # exits nonzero. That is a client error (404 upstream), not a 500.
        raise ValueError(
            f"no common history between {base!r} and {head!r}") from exc

    base_files = _changed_files(repo, merge_base, base_sha)
    head_files = _changed_files(repo, merge_base, head_sha)
    common = sorted(base_files & head_files)

    overlaps: list[FileOverlap] = []
    weight = 0.0
    for path in common:
        base_blob, head_blob = _blob(repo, base_sha, path), _blob(repo, head_sha, path)
        if base_blob == head_blob:
            continue  # both sides made the identical change — git merges clean
        if base_blob is None or head_blob is None:
            # The file is in `common`, so both sides changed it against
            # the merge-base: one side deleted a file the other edited.
            # That is a modify/delete conflict, not a clean merge (the
            # v2 item 5 harness measured it against a real merge).
            weight += 2.0
            overlaps.append(FileOverlap(path=path, symbols=[], shared_lines=0))
            continue
        base_lines = changed_lines(repo, merge_base, base_sha, path)
        head_lines = changed_lines(repo, merge_base, head_sha, path)
        base_syms = touched_symbols(
            extract_symbols(base_blob, path), base_lines)
        head_syms = touched_symbols(
            extract_symbols(head_blob, path), head_lines)
        sym_overlap = sorted(base_syms & head_syms)
        # A line both sides changed to different content is the
        # strongest signal there is, grammar or not (the item 5
        # harness measured a same-line text edit scoring 0.091).
        # A shared line number with identical content on both sides
        # merges clean, so it does not count.
        base_text = base_blob.decode("utf-8", errors="replace").splitlines()
        head_text = head_blob.decode("utf-8", errors="replace").splitlines()
        shared = {
            n for n in base_lines & head_lines
            if (base_text[n - 1] if n <= len(base_text) else None)
            != (head_text[n - 1] if n <= len(head_text) else None)
        }
        # Symbol overlap carries the signal, but git merges edits
        # inside one symbol cleanly when they are far apart (the
        # harness's same-function-far-apart false positive), so
        # discount it when no changed lines are anywhere near.
        sym_union = base_syms | head_syms
        sym_weight = len(sym_overlap) / max(1, len(sym_union))
        if sym_overlap and base_lines and head_lines and not shared:
            nearest = min(abs(a - b) for a in base_lines for b in head_lines)
            if nearest > 6:
                sym_weight *= 0.25
        weight += sym_weight
        if shared:
            weight += 1.0
        weight += min(1.0, len(shared) / 10)
        if sym_overlap or shared:
            overlaps.append(FileOverlap(
                path=path, symbols=sym_overlap, shared_lines=len(shared)))

    probability = round(weight / (1 + weight), 3) if weight else 0.0
    flat = sorted(f"{f.path}:{s}" for f in overlaps for s in f.symbols)

    if not common:
        explanation = (
            f"{base} and {head} touch no common files — the merge should be clean.")
    elif not overlaps:
        explanation = (
            f"{len(common)} file(s) touched by both branches, but different "
            f"symbols — conflict risk is low.")
    elif not flat and any(f.shared_lines for f in overlaps):
        files = ", ".join(
            f"`{f.path}`" for f in overlaps if f.shared_lines)
        explanation = (
            f"Both branches edit the same lines in {files} — "
            f"expect a merge conflict there.")
    elif not flat:
        files = ", ".join(f"`{f.path}`" for f in overlaps[:5])
        explanation = (
            f"One branch deletes {files} while the other edits it — "
            f"expect a modify/delete conflict.")
    elif probability < 0.5:
        names = ", ".join(f"`{s}`" for s in flat[:5])
        more = f" (+{len(flat) - 5} more)" if len(flat) > 5 else ""
        explanation = (
            f"Both branches edit {names}{more}, but far apart — "
            f"conflict risk is low.")
    else:
        names = ", ".join(f"`{s}`" for s in flat[:5])
        more = f" (+{len(flat) - 5} more)" if len(flat) > 5 else ""
        explanation = (
            f"Both branches edit {names}{more} — expect a merge conflict there.")

    return ConflictPrediction(
        base=base, head=head, probability=probability,
        overlapping_symbols=flat, explanation=explanation,
        overlapping_files=overlaps,
    )

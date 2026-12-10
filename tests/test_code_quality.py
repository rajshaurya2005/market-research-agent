from __future__ import annotations

import ast
import importlib
import io
import tokenize
import unittest
from pathlib import Path

import market_agent
from market_agent.tools import ALL_AGENT_TOOLS

REPO_ROOT = Path(__file__).resolve().parent.parent
MARKET_AGENT_DIR = REPO_ROOT / "market_agent"
ENTRYPOINT_FILE = REPO_ROOT / "run_market_agent.py"
TESTS_DIR = REPO_ROOT / "tests"

MAX_PROD_FILE_LINES = 350
MAX_FUNCTION_BODY_LINES = 45
MAX_AST_NESTING_DEPTH = 3
MAX_CYCLOMATIC_COMPLEXITY = 10
EXPECTED_TOOL_COUNT = 13
EXPECTED_PUBLIC_EXPORTS = 57

CONTROL_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.TryStar,
    ast.Match,
)
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
BRANCH_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp, ast.ExceptHandler, ast.Assert)


def _production_py_files() -> list[Path]:
    return sorted(list(MARKET_AGENT_DIR.rglob("*.py")) + [ENTRYPOINT_FILE])


def _test_py_files() -> list[Path]:
    return sorted(TESTS_DIR.rglob("*.py"))


def _all_py_files() -> list[Path]:
    return _production_py_files() + _test_py_files()


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _executable_body_lines(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    stmts = fn.body
    if (
        stmts
        and isinstance(stmts[0], ast.Expr)
        and isinstance(stmts[0].value, ast.Constant)
        and isinstance(stmts[0].value.value, str)
    ):
        stmts = stmts[1:]
    if not stmts:
        return 0
    return (stmts[-1].end_lineno or stmts[-1].lineno) - stmts[0].lineno + 1


def _ast_nesting_depth(node: ast.AST, depth: int = 0) -> int:
    max_depth = depth
    for child in ast.iter_child_nodes(node):
        if isinstance(child, SCOPE_NODES):
            continue
        if isinstance(child, CONTROL_NODES):
            is_elif = (
                isinstance(node, ast.If)
                and isinstance(child, ast.If)
                and len(node.orelse) == 1
                and child is node.orelse[0]
            )
            next_depth = depth if is_elif else depth + 1
            max_depth = max(max_depth, _ast_nesting_depth(child, next_depth))
        else:
            max_depth = max(max_depth, _ast_nesting_depth(child, depth))
    return max_depth


def _cyclomatic_complexity(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    complexity = 1
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, SCOPE_NODES):
            continue
        if isinstance(node, BRANCH_NODES):
            complexity += 1
        elif isinstance(node, ast.BoolOp):
            complexity += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            complexity += 1 + len(node.ifs)
        elif isinstance(node, ast.Match):
            complexity += len(node.cases)
        stack.extend(ast.iter_child_nodes(node))
    return complexity


def _module_name_for(path: Path) -> str:
    parts = list(path.relative_to(REPO_ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_import_from(current_mod: str, is_pkg: bool, level: int, target: str | None) -> str:
    if level == 0:
        return target or ""
    parts = current_mod.split(".")
    base = parts if is_pkg else parts[:-1]
    up = level - 1
    prefix = base[: len(base) - up] if up > 0 else base
    if target:
        return ".".join(prefix + target.split("."))
    return ".".join(prefix)


def _find_import_cycles(files: list[Path]) -> list[list[str]]:
    mods = {_module_name_for(path): path for path in files}
    edges: dict[str, set[str]] = {mod: set() for mod in mods}
    for mod, path in mods.items():
        is_pkg = path.name == "__init__.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in mods:
                        edges[mod].add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                resolved = _resolve_import_from(mod, is_pkg, node.level, node.module)
                if resolved in mods:
                    edges[mod].add(resolved)
                for alias in node.names:
                    sub = f"{resolved}.{alias.name}" if resolved else alias.name
                    if sub in mods:
                        edges[mod].add(sub)

    color: dict[str, int] = {mod: 0 for mod in mods}
    path_stack: list[str] = []
    cycles: list[list[str]] = []

    def _dfs(node_mod: str) -> None:
        color[node_mod] = 1
        path_stack.append(node_mod)
        for dep in sorted(edges[node_mod]):
            if dep == node_mod:
                continue
            if color[dep] == 1:
                idx = path_stack.index(dep)
                cycles.append(path_stack[idx:] + [dep])
            elif color[dep] == 0:
                _dfs(dep)
        path_stack.pop()
        color[node_mod] = 2

    for mod in sorted(mods):
        if color[mod] == 0:
            _dfs(mod)
    return cycles


class TestCodeQualityInvariants(unittest.TestCase):
    def test_zero_hash_comments_across_all_python_files(self) -> None:
        offenders: list[str] = []
        for path in _all_py_files():
            src = path.read_text(encoding="utf-8")
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type == tokenize.COMMENT:
                    offenders.append(f"{_rel(path)}:{tok.start[0]} {tok.string!r}")
        self.assertEqual(offenders, [], f"Hash comments found: {offenders}")

    def test_zero_module_level_docstrings_and_preserve_tool_docstrings(self) -> None:
        offenders: list[str] = []
        for path in _all_py_files():
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            if ast.get_docstring(tree) is not None:
                offenders.append(_rel(path))
        self.assertEqual(offenders, [], f"Module-level docstrings found: {offenders}")

        for tool_fn in ALL_AGENT_TOOLS:
            doc = getattr(tool_fn._tool_func, "__doc__", None) or ""
            self.assertTrue(doc.strip(), f"Missing @tool docstring on {tool_fn._tool_func.__name__}")

    def test_zero_bare_or_broad_exception_handlers_in_production(self) -> None:
        offenders: list[str] = []
        for path in _production_py_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ExceptHandler):
                    continue
                if node.type is None:
                    offenders.append(f"{_rel(path)}:{node.lineno} bare except")
                elif isinstance(node.type, ast.Name) and node.type.id == "Exception":
                    offenders.append(f"{_rel(path)}:{node.lineno} except Exception")
                elif isinstance(node.type, ast.Tuple):
                    for elt in node.type.elts:
                        if isinstance(elt, ast.Name) and elt.id == "Exception":
                            offenders.append(f"{_rel(path)}:{node.lineno} tuple except Exception")
        self.assertEqual(offenders, [], f"Broad exception handlers found: {offenders}")

    def test_production_file_line_cap_350(self) -> None:
        prod_files = _production_py_files()
        self.assertGreater(len(prod_files), 1)
        offenders: list[str] = []
        for path in prod_files:
            count = len(path.read_text(encoding="utf-8").splitlines())
            if count > MAX_PROD_FILE_LINES:
                offenders.append(f"{_rel(path)} ({count}L > {MAX_PROD_FILE_LINES}L)")
        self.assertEqual(offenders, [], f"Production files exceed line cap: {offenders}")

    def test_production_function_body_line_cap_45(self) -> None:
        offenders: list[str] = []
        for path in _production_py_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    body_lines = _executable_body_lines(node)
                    if body_lines > MAX_FUNCTION_BODY_LINES:
                        offenders.append(
                            f"{_rel(path)}:{node.lineno} {node.name} ({body_lines}L > {MAX_FUNCTION_BODY_LINES}L)"
                        )
        self.assertEqual(offenders, [], f"Functions exceed body line cap: {offenders}")

    def test_production_max_ast_nesting_depth_3(self) -> None:
        offenders: list[str] = []
        for path in _production_py_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    depth = _ast_nesting_depth(node, 0)
                    if depth > MAX_AST_NESTING_DEPTH:
                        offenders.append(
                            f"{_rel(path)}:{node.lineno} {node.name} (depth={depth} > {MAX_AST_NESTING_DEPTH})"
                        )
        self.assertEqual(offenders, [], f"Functions exceed max AST nesting depth: {offenders}")

    def test_production_cyclomatic_complexity_cap_10(self) -> None:
        offenders: list[str] = []
        for path in _production_py_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    cc = _cyclomatic_complexity(node)
                    if cc > MAX_CYCLOMATIC_COMPLEXITY:
                        offenders.append(
                            f"{_rel(path)}:{node.lineno} {node.name} (cc={cc} > {MAX_CYCLOMATIC_COMPLEXITY})"
                        )
        self.assertEqual(offenders, [], f"Functions exceed cyclomatic complexity cap: {offenders}")

    def test_exact_public_exports_and_tool_inventory(self) -> None:
        self.assertEqual(len(ALL_AGENT_TOOLS), EXPECTED_TOOL_COUNT)
        tool_names = [t.tool_name for t in ALL_AGENT_TOOLS]
        self.assertEqual(len(set(tool_names)), EXPECTED_TOOL_COUNT)

        public_exports = list(market_agent.__all__)
        self.assertEqual(len(public_exports), EXPECTED_PUBLIC_EXPORTS)
        self.assertEqual(len(set(public_exports)), EXPECTED_PUBLIC_EXPORTS)
        missing = [name for name in public_exports if not hasattr(market_agent, name)]
        self.assertEqual(missing, [], f"Missing public exports on market_agent: {missing}")

    def test_zero_circular_imports_across_market_agent_subpackages(self) -> None:
        pkg_files = sorted(MARKET_AGENT_DIR.rglob("*.py"))
        self.assertGreater(len(pkg_files), 1)
        cycles = _find_import_cycles(pkg_files)
        self.assertEqual(cycles, [], f"Circular imports detected: {cycles}")

        for path in pkg_files:
            mod_name = _module_name_for(path)
            imported = importlib.import_module(mod_name)
            self.assertIsNotNone(imported)


if __name__ == "__main__":
    unittest.main()

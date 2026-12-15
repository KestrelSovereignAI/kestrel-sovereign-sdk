"""Architect ruling rv-4412-2: kestrel_sdk.objectstore can be lifted out unedited.

K1: every non-backend module imports only the standard library and its own
package, by relative import (checked statically, including TYPE_CHECKING
blocks and function-local imports). K2: the directory loads under another
top-level name behind an import hook that refuses everything else, and
``import kestrel_sdk.objectstore`` loads no backend client library. K3: a
backend imports only the standard library, its package and its own extra's
client library. K4: the package docstring states the move-out triggers.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

PACKAGE_DIR = Path(importlib.util.find_spec("kestrel_sdk.objectstore").origin).parent

BACKEND_LIBRARIES: dict[str, tuple[str, ...]] = {
    "gcs.py": ("google.cloud.storage", "google.api_core"),
    "azure_blob.py": ("azure.storage.blob", "azure.core"),
    "s3.py": ("boto3", "botocore"),
}
"""Each backend module and the only third-party modules it may import (K3)."""

CORE_MODULES = {"__init__.py", "_base.py", "_validation.py", "errors.py", "models.py", "protocol.py"}

RV_4412_2 = (
    "rv-4412-2: every non-backend module in kestrel_sdk.objectstore imports only the standard "
    "library and its own package, by relative import, so the package directory can be lifted "
    "into its own distribution under a different top-level name with no source edit. Remove the "
    "import rather than relaxing this test. If the module truly needs more, that is a move-out "
    "decision: see triggers T1-T3 in kestrel_sdk/objectstore/__init__.py, on which the module "
    "moves to its own distribution and kestrel_sdk.objectstore becomes a re-export."
)

RV_4412_2_K3 = (
    "rv-4412-2 K3: a backend module imports only the standard library, its own package "
    "(relative) and its own extra's client library. Any other kestrel_sdk import must be added "
    "here deliberately and listed by name in the PR body."
)

_DYNAMIC_IMPORTS = {"__import__", "import_module"}


def _is_stdlib(module: str) -> bool:
    return module.partition(".")[0] in sys.stdlib_module_names


def _within(module: str, prefixes: tuple[str, ...]) -> bool:
    return any(module == prefix or module.startswith(prefix + ".") for prefix in prefixes)


def import_violations(
    source: str, path: str, *, depth: int, allowed: Callable[[str], bool]
) -> list[str]:
    """Every import in ``source`` that leaves the stdlib, ``allowed`` or the package.

    ``depth`` is how many directories the module sits below the package root;
    a relative import may climb at most to that root.
    """
    violations = []
    for node in ast.walk(ast.parse(source, filename=path)):
        where = f"{path}:{getattr(node, 'lineno', '?')}"
        if isinstance(node, ast.Import):
            violations += [f"{where}: import {alias.name}" for alias in node.names if not allowed(alias.name)]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                # ``from google.cloud import storage`` imports google.cloud.storage.
                names = [f"{node.module}.{alias.name}" for alias in node.names]
                violations += [f"{where}: from {node.module} import {name}" for name in names if not allowed(name)]
            elif node.level > depth + 1:
                violations.append(f"{where}: relative import climbs {node.level} levels, out of the package")
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in _DYNAMIC_IMPORTS:
                violations.append(f"{where}: dynamic import via {name}()")
    return violations


def _modules() -> list[Path]:
    return sorted(PACKAGE_DIR.rglob("*.py"))


def _depth(path: Path) -> int:
    return len(path.relative_to(PACKAGE_DIR).parts) - 1


def _relative(path: Path) -> str:
    return path.relative_to(PACKAGE_DIR).as_posix()


def _run(script: str, *args: str) -> dict:
    completed = subprocess.run(
        [sys.executable, "-I", "-c", script, *args], capture_output=True, text=True, timeout=120
    )
    assert completed.returncode == 0, f"{RV_4412_2}\nsubprocess failed:\n{completed.stderr}"
    return json.loads(completed.stdout)


# --- K1 ----------------------------------------------------------------------------


def test_k1_non_backend_modules_import_only_the_stdlib_and_their_package() -> None:
    checked, violations = set(), []
    for path in _modules():
        if _relative(path) in BACKEND_LIBRARIES:
            continue
        checked.add(_relative(path))
        violations += import_violations(
            path.read_text(encoding="utf-8"), f"kestrel_sdk/objectstore/{_relative(path)}",
            depth=_depth(path), allowed=_is_stdlib,
        )

    assert CORE_MODULES <= checked, f"{RV_4412_2}\nthe check did not see the core modules: {sorted(checked)}"
    assert not violations, RV_4412_2 + "\n" + "\n".join(violations)


@pytest.mark.parametrize(
    "source",
    [
        "import kestrel_sdk",
        "import kestrel_sdk.objectstore",
        "from kestrel_sdk.objectstore import errors",
        "from kestrel_sdk.objectstore.errors import ObjectStoreError",
        "from kestrel_sdk import resources",
        "import pydantic",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import pydantic",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from kestrel_sdk.resources import ResourceScope",
        "def load():\n    import boto3",
        "class Store:\n    def client(self):\n        from google.cloud import storage",
        "from .. import resources",
        "from ..resources import ResourceScope",
        "import importlib\nimportlib.import_module('pydantic')",
        "__import__('kestrel_sdk')",
    ],
)
def test_k1_check_flags_every_forbidden_import_form(source: str) -> None:
    assert import_violations(source, "probe.py", depth=0, allowed=_is_stdlib), (
        f"{RV_4412_2}\nthe K1 check missed a forbidden import in:\n{source}"
    )


def test_k1_check_accepts_the_stdlib_and_relative_imports() -> None:
    source = (
        "from __future__ import annotations\n"
        "import dataclasses\n"
        "from collections.abc import Mapping\n"
        "from . import models\n"
        "from .errors import ObjectStoreError\n"
        "def lazy():\n"
        "    import json\n"
    )

    flagged = import_violations(source, "probe.py", depth=0, allowed=_is_stdlib)
    assert flagged == [], f"{RV_4412_2}\nthe K1 check refused a stdlib/relative import: {flagged}"
    flagged = import_violations("from ..errors import X", "sub/probe.py", depth=1, allowed=_is_stdlib)
    assert flagged == [], f"{RV_4412_2}\nthe K1 check refused an in-package relative import: {flagged}"


# --- K2 ------------------------------------------------------------------------------

_LIFT_SCRIPT = r"""
import importlib, importlib.abc, importlib.util, json, sys
from pathlib import Path

package_dir = Path(sys.argv[1])
backends = set(json.loads(sys.argv[2]))
LIFTED = "liftedobjectstore"


def importer():
    # The module whose code is importing, skipping the import machinery.
    frame = sys._getframe(2)
    while frame is not None:
        name = frame.f_globals.get("__name__", "")
        if not name.startswith(("importlib", "_frozen_importlib")):
            return name
        frame = frame.f_back
    return ""


class StdlibOnly(importlib.abc.MetaPathFinder):
    def __init__(self):
        self.refused = []

    def find_spec(self, fullname, path=None, target=None):
        root = fullname.partition(".")[0]
        if root == LIFTED or root in sys.stdlib_module_names:
            return None
        # The stdlib may probe optional modules itself (Python 3.11's copy
        # tries Jython's org.python.core); record who asked.
        self.refused.append((fullname, importer()))
        raise ImportError(f"rv-4412-2 hook refused {fullname!r}")


hook = StdlibOnly()
sys.meta_path.insert(0, hook)
before = set(sys.modules)

spec = importlib.util.spec_from_file_location(
    LIFTED, package_dir / "__init__.py", submodule_search_locations=[str(package_dir)]
)
package = importlib.util.module_from_spec(spec)
sys.modules[LIFTED] = package
spec.loader.exec_module(package)

exported = {name: getattr(package, name).__module__ for name in package.__all__}
imported = []
for path in sorted(package_dir.rglob("*.py")):
    relative = path.relative_to(package_dir)
    if relative.as_posix() in backends:
        continue
    parts = [part for part in relative.with_suffix("").parts if part != "__init__"]
    imported.append(importlib.import_module(".".join([LIFTED, *parts])).__name__)

stat = package.ObjectStat(version="v1", size=3, metadata={"owner": "kite"})
error = package.VersionMismatchError("key", "v1")
new_modules = sorted(set(sys.modules) - before)

try:
    import pydantic  # installed in this environment: only the hook can refuse it
    control = None
except ImportError as refused:
    control = str(refused)

print(json.dumps({
    "exported": exported,
    "imported": imported,
    "outside": [m for m in new_modules if m.partition(".")[0] not in (LIFTED, *sys.stdlib_module_names)],
    "kestrel_sdk_loaded": sorted(m for m in sys.modules if m.partition(".")[0] == "kestrel_sdk"),
    "refused_for_package": [
        f"{name} (imported by {by})" for name, by in hook.refused
        if by.partition(".")[0] == LIFTED
    ],
    "protocol_is_class": isinstance(package.ObjectStore, type),
    "stat_version": stat.version,
    "error_is_store_error": isinstance(error, package.ObjectStoreError),
    "control": control,
}))
"""


def test_k2_package_lifts_under_another_name_behind_a_stdlib_only_hook() -> None:
    result = _run(_LIFT_SCRIPT, str(PACKAGE_DIR), json.dumps(sorted(BACKEND_LIBRARIES)))

    assert result["control"] == "rv-4412-2 hook refused 'pydantic'", (
        f"{RV_4412_2}\nthe import hook was not active: {result['control']!r}"
    )
    assert result["refused_for_package"] == [], (
        f"{RV_4412_2}\nthe lifted package imported refused modules: {result['refused_for_package']}"
    )
    assert result["outside"] == [], f"{RV_4412_2}\nmodules outside the stdlib were loaded: {result['outside']}"
    assert result["kestrel_sdk_loaded"] == [], (
        f"{RV_4412_2}\nthe lifted package loaded kestrel_sdk: {result['kestrel_sdk_loaded']}"
    )
    for name in ("ObjectStore", "ObjectStat", "ObjectStoreError", "VersionMismatchError", "MissingExtraError"):
        assert result["exported"][name].startswith("liftedobjectstore."), (
            f"{RV_4412_2}\n{name} did not come from the lifted copy: {result['exported'][name]}"
        )
    expected = {"liftedobjectstore", *(f"liftedobjectstore.{name[:-3]}" for name in CORE_MODULES - {"__init__.py"})}
    assert expected <= set(result["imported"]), f"{RV_4412_2}\nnot every core module loaded: {result['imported']}"
    assert result["protocol_is_class"] and result["stat_version"] == "v1" and result["error_is_store_error"], (
        f"{RV_4412_2}\nthe lifted package's types misbehaved: {result}"
    )


_CLIENT_LIBRARY_SCRIPT = r"""
import json, sys

CLIENT_LIBRARIES = ("google.cloud.storage", "google.resumable_media", "azure", "boto3", "botocore", "s3transfer")


def loaded():
    return sorted(
        name for name in sys.modules
        if any(name == library or name.startswith(library + ".") for library in CLIENT_LIBRARIES)
    )


import kestrel_sdk.objectstore
after_package = loaded()
import kestrel_sdk.objectstore.azure_blob, kestrel_sdk.objectstore.gcs, kestrel_sdk.objectstore.s3
after_backend_modules = loaded()
import azure.storage.blob, boto3, google.cloud.storage  # the check must see them once loaded
after_control = loaded()
print(json.dumps({"package": after_package, "backend_modules": after_backend_modules, "control": after_control}))
"""


def test_k2_importing_objectstore_loads_no_backend_client_library() -> None:
    result = _run(_CLIENT_LIBRARY_SCRIPT)

    assert result["package"] == [], (
        f"{RV_4412_2}\nimport kestrel_sdk.objectstore loaded client libraries: {result['package']}"
    )
    assert result["backend_modules"] == [], (
        f"{RV_4412_2}\nimporting the backend modules loaded client libraries: {result['backend_modules']}"
    )
    for library in ("google.cloud.storage", "azure.storage.blob", "boto3", "botocore"):
        assert library in result["control"], f"{RV_4412_2}\nthe sys.modules check cannot see {library}"


# --- K3 ------------------------------------------------------------------------------


@pytest.mark.parametrize("backend", sorted(BACKEND_LIBRARIES))
def test_k3_backend_imports_only_its_own_client_library(backend: str) -> None:
    path = PACKAGE_DIR / backend
    libraries = BACKEND_LIBRARIES[backend]

    violations = import_violations(
        path.read_text(encoding="utf-8"), f"kestrel_sdk/objectstore/{backend}",
        depth=_depth(path), allowed=lambda module: _is_stdlib(module) or _within(module, libraries),
    )

    assert not violations, RV_4412_2_K3 + "\n" + "\n".join(violations)


@pytest.mark.parametrize("backend", sorted(BACKEND_LIBRARIES))
def test_k3_backend_imports_its_client_library_only_inside_functions(backend: str) -> None:
    """Module-level imports may only be TYPE_CHECKING-guarded, so the module imports without its extra."""
    tree = ast.parse((PACKAGE_DIR / backend).read_text(encoding="utf-8"))
    libraries = BACKEND_LIBRARIES[backend]
    eager = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            eager += [alias.name for alias in node.names if _within(alias.name, libraries)]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and _within(node.module or "", libraries):
            eager.append(node.module)

    assert not eager, f"{RV_4412_2_K3}\n{backend} imports {eager} at module level"


def test_k3_every_backend_module_is_listed() -> None:
    present = {_relative(path) for path in _modules()}

    assert set(BACKEND_LIBRARIES) <= present
    unclassified = present - CORE_MODULES - set(BACKEND_LIBRARIES)
    assert not unclassified, (
        f"{RV_4412_2}\nclassify each new module as core (stdlib-only) or a backend: {sorted(unclassified)}"
    )


# --- K4 ----------------------------------------------------------------------------------


def test_k4_package_docstring_states_the_move_out_triggers() -> None:
    docstring = ast.get_docstring(ast.parse((PACKAGE_DIR / "__init__.py").read_text(encoding="utf-8"))) or ""
    flat = " ".join(docstring.split())

    for required in (
        "rv-4412-2",
        "imports only the standard library and its own package, by relative import",
        "T1: something that cannot take pydantic needs the types",
        "T2: the SDK's base dependencies grow beyond pydantic and idna",
        "T3: a frinz-catalog release is forced or blocked by an SDK minor that did not touch objectstore",
        "becomes a re-export",
    ):
        assert required in flat, f"rv-4412-2 K4: the kestrel_sdk/objectstore/__init__.py docstring must state {required!r}"

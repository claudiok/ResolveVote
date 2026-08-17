"""Discovery and import of Blackmagic Design's shipped scripting module."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys
from types import ModuleType
from typing import Iterable

from .errors import ResolveModuleError, UnsupportedPlatformError


MODULE_NAME = "DaVinciResolveScript"
STANDARD_SCRIPT_API = Path(
    "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
)


def candidate_module_paths() -> tuple[Path, ...]:
    """Return module directories in precedence order."""

    candidates: list[Path] = []
    configured = os.environ.get("RESOLVE_SCRIPT_API")
    if configured:
        configured_path = Path(configured).expanduser()
        if configured_path.name == "Modules":
            candidates.append(configured_path)
        else:
            candidates.extend((configured_path / "Modules", configured_path))

    candidates.append(STANDARD_SCRIPT_API / "Modules")
    return tuple(_unique_paths(candidates))


def _configured_module_paths() -> tuple[Path, ...]:
    configured = os.environ.get("RESOLVE_SCRIPT_API")
    if not configured:
        return ()
    configured_path = Path(configured).expanduser()
    if configured_path.name == "Modules":
        return (configured_path,)
    return (configured_path / "Modules", configured_path)


def _unique_paths(paths: Iterable[Path]) -> Iterable[Path]:
    seen: set[str] = set()
    for path in paths:
        key = str(path)
        if key not in seen:
            seen.add(key)
            yield path


def load_resolve_script_module() -> ModuleType:
    """Import Resolve's Python bridge from the environment or standard macOS path."""

    if sys.platform != "darwin":
        raise UnsupportedPlatformError(sys.platform)

    configured_paths = _configured_module_paths()
    for module_path in configured_paths:
        if (module_path / f"{MODULE_NAME}.py").is_file():
            return _import_from(module_path)

    try:
        return importlib.import_module(MODULE_NAME)
    except ModuleNotFoundError as exc:
        if exc.name != MODULE_NAME:
            raise ResolveModuleError(
                f"Resolve's scripting module could not load a dependency: {exc}."
            ) from exc
    except (ImportError, OSError) as exc:
        raise ResolveModuleError(
            f"Resolve's scripting module could not be loaded: {exc}."
        ) from exc

    searched = [str(path) for path in configured_paths]
    for module_path in (STANDARD_SCRIPT_API / "Modules",):
        searched.append(str(module_path))
        if not (module_path / f"{MODULE_NAME}.py").is_file():
            continue
        return _import_from(module_path)

    locations = ", ".join(searched) or "no configured locations"
    raise ResolveModuleError(
        "Could not find DaVinciResolveScript.py. "
        f"Searched: {locations}. Set RESOLVE_SCRIPT_API to Resolve's Developer/Scripting directory."
    )


def _import_from(module_path: Path) -> ModuleType:
    path_string = str(module_path)
    if path_string in sys.path:
        sys.path.remove(path_string)
    sys.path.insert(0, path_string)
    try:
        return importlib.import_module(MODULE_NAME)
    except (ImportError, OSError) as exc:
        raise ResolveModuleError(
            f"Resolve's scripting module at {module_path} could not be loaded: {exc}."
        ) from exc

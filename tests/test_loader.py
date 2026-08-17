from __future__ import annotations

import os
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

from resolve_vote import ResolveModuleError, UnsupportedPlatformError
from resolve_vote import loader


class LoaderTests(unittest.TestCase):
    def test_candidate_paths_put_configured_api_first(self) -> None:
        with patch.dict(os.environ, {"RESOLVE_SCRIPT_API": "/custom/Scripting"}):
            paths = loader.candidate_module_paths()

        self.assertEqual(paths[0], Path("/custom/Scripting/Modules"))
        self.assertEqual(paths[1], Path("/custom/Scripting"))
        self.assertEqual(paths[-1], loader.STANDARD_SCRIPT_API / "Modules")

    def test_modules_directory_override_is_not_doubled(self) -> None:
        with patch.dict(os.environ, {"RESOLVE_SCRIPT_API": "/custom/Modules"}):
            paths = loader.candidate_module_paths()
        self.assertEqual(paths[0], Path("/custom/Modules"))

    def test_explicit_api_path_precedes_ambient_import(self) -> None:
        sentinel = ModuleType("sentinel")
        fake_sys_path = list(sys.path)

        def exists(path: Path) -> bool:
            return str(path) == "/custom/Scripting/Modules/DaVinciResolveScript.py"

        with (
            patch.object(sys, "platform", "darwin"),
            patch.object(sys, "path", fake_sys_path),
            patch.dict(os.environ, {"RESOLVE_SCRIPT_API": "/custom/Scripting"}),
            patch.object(Path, "is_file", exists),
            patch.object(loader.importlib, "import_module", return_value=sentinel) as imported,
        ):
            result = loader.load_resolve_script_module()

        self.assertIs(result, sentinel)
        self.assertEqual(fake_sys_path[0], "/custom/Scripting/Modules")
        imported.assert_called_once_with("DaVinciResolveScript")

    def test_ambient_import_is_used_without_override(self) -> None:
        sentinel = ModuleType("sentinel")
        with (
            patch.object(sys, "platform", "darwin"),
            patch.dict(os.environ, {}, clear=True),
            patch.object(loader.importlib, "import_module", return_value=sentinel),
        ):
            self.assertIs(loader.load_resolve_script_module(), sentinel)

    def test_missing_module_has_stable_error(self) -> None:
        missing = ModuleNotFoundError(
            "No module named DaVinciResolveScript", name="DaVinciResolveScript"
        )
        with (
            patch.object(sys, "platform", "darwin"),
            patch.dict(os.environ, {}, clear=True),
            patch.object(loader.importlib, "import_module", side_effect=missing),
            patch.object(Path, "is_file", return_value=False),
        ):
            with self.assertRaises(ResolveModuleError) as context:
                loader.load_resolve_script_module()
        self.assertIn("Could not find DaVinciResolveScript.py", str(context.exception))

    def test_non_macos_platform_is_explicit(self) -> None:
        with patch.object(sys, "platform", "linux"):
            with self.assertRaises(UnsupportedPlatformError):
                loader.load_resolve_script_module()


if __name__ == "__main__":
    unittest.main()


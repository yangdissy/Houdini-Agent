# -*- coding: utf-8 -*-
"""Development launcher reload tests."""

import importlib
import os
import sys
import types
import unittest
from unittest import mock

import houdini_agent_launcher


class LauncherDevReloadTest(unittest.TestCase):
    def test_visible_window_is_reused_before_module_reload(self):
        window = mock.Mock()
        old_main = types.SimpleNamespace(_main_window=window)
        with mock.patch.dict(sys.modules, {'houdini_agent.main': old_main}), mock.patch.dict(
            os.environ, {'HOUDINI_AGENT_DEV_RELOAD': '1'}
        ):
            self.assertIs(houdini_agent_launcher.launch_houdini_agent(), window)
            self.assertIs(sys.modules['houdini_agent.main'], old_main)
        window.activateWindow.assert_called_once()

    def test_dev_launch_clears_all_package_modules_and_disables_nested_reload(self):
        saved_modules = {
            name: module
            for name, module in sys.modules.items()
            if name == "houdini_agent" or name.startswith("houdini_agent.")
            or name == "shared" or name.startswith("shared.")
            or name == "plugins" or name.startswith("plugins.")
        }
        stale_module = types.ModuleType("houdini_agent.core.send_orchestrator_mixin")
        sys.modules[stale_module.__name__] = stale_module
        stale_shared = types.ModuleType("shared.user_paths")
        sys.modules[stale_shared.__name__] = stale_shared
        stale_plugin = types.ModuleType("plugins.example")
        sys.modules[stale_plugin.__name__] = stale_plugin
        observed_reload_values = []
        hidden_window = mock.Mock()
        hidden_window.isVisible.return_value = False
        sys.modules['houdini_agent.main'] = types.SimpleNamespace(_main_window=hidden_window)

        fake_main = types.ModuleType("houdini_agent.main")

        def show_tool():
            self.assertIs(fake_main._main_window, hidden_window)
            observed_reload_values.append(os.environ.get("HOUDINI_AGENT_DEV_RELOAD"))
            return "window"

        fake_main.show_tool = show_tool

        def fake_register(package_name, package_dir):
            package = types.ModuleType(package_name)
            package.__path__ = [package_dir]
            package.__package__ = package_name
            sys.modules[package_name] = package
            return package

        real_module_from_spec = importlib.util.module_from_spec

        def fake_module_from_spec(spec):
            if spec.name == "houdini_agent.main":
                return fake_main
            return real_module_from_spec(spec)

        old_reload = os.environ.get("HOUDINI_AGENT_DEV_RELOAD")
        os.environ["HOUDINI_AGENT_DEV_RELOAD"] = "1"
        stale_modules_were_cleared = False
        try:
            with mock.patch.object(
                houdini_agent_launcher, "_is_dev_reload_enabled", return_value=True
            ), mock.patch.object(
                importlib.util, "module_from_spec", side_effect=fake_module_from_spec
            ), mock.patch.object(
                houdini_agent_launcher.importlib.util, "spec_from_file_location"
            ) as spec_from_file:
                package_spec = mock.Mock()
                package_spec.loader.exec_module.side_effect = lambda module: None
                main_spec = mock.Mock(name="main_spec")
                main_spec.name = "houdini_agent.main"
                main_spec.loader.exec_module.side_effect = lambda module: None
                spec_from_file.side_effect = [package_spec, package_spec, package_spec, main_spec]

                with mock.patch.dict(
                    houdini_agent_launcher.__dict__, {"_register_pkg": fake_register}, clear=False
                ):
                    result = houdini_agent_launcher.launch_houdini_agent()
                    stale_modules_were_cleared = (
                        sys.modules.get(stale_module.__name__) is not stale_module
                        and sys.modules.get(stale_shared.__name__) is not stale_shared
                        and sys.modules.get(stale_plugin.__name__) is not stale_plugin
                    )
        finally:
            if old_reload is None:
                os.environ.pop("HOUDINI_AGENT_DEV_RELOAD", None)
            else:
                os.environ["HOUDINI_AGENT_DEV_RELOAD"] = old_reload
            for name in list(sys.modules):
                if name == "houdini_agent" or name.startswith("houdini_agent.") \
                    or name == "shared" or name.startswith("shared.") \
                    or name == "plugins" or name.startswith("plugins."):
                    sys.modules.pop(name, None)
            sys.modules.update(saved_modules)

        self.assertEqual("window", result)
        self.assertTrue(stale_modules_were_cleared)
        self.assertEqual(["0"], observed_reload_values)


if __name__ == "__main__":
    unittest.main()
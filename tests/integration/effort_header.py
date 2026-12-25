"""Isolated real Qt header checks. Never write the user's QSettings."""
import os
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from houdini_agent.qt_compat import QtWidgets, QtCore, PYSIDE_VERSION
from houdini_agent.ui.header import HeaderMixin
from houdini_agent.ui import preferences_mixin as prefs



class Panel(QtWidgets.QWidget, HeaderMixin, prefs.PreferencesMixin):
    def _load_custom_provider_config(self):
        pass

    def _update_key_status(self):
        pass

    def _refresh_stale_model_catalog(self, p):
        pass

    def _on_mode_changed(self, i):
        pass

    def _on_auto_read_changed(self, i):
        pass

    def __init__(self):
        super().__init__()
        self._is_running = False
        self.header = self._build_header()
        self.mode_combo = QtWidgets.QComboBox()
        self.read_combo = QtWidgets.QComboBox()
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        for combo in (self.provider_combo, self.model_combo):
            combo.currentIndexChanged.connect(self._save_model_preference)
        self.think_check.toggled.connect(self._save_model_preference)
        self._load_model_preference(restore_provider = True)

    def select(self, provider, model):
        self.provider_combo.setCurrentIndex(self.provider_combo.findData(provider))
        self.model_combo.setCurrentText(model)
        assert self.model_combo.currentText() == model
        assert self._current_provider() == provider

    def choose(self, level):
        i = self.effort_combo.findData(level)
        assert i >= 0, level
        self.effort_combo.setCurrentIndex(i)

    def check(self, level):
        assert self.effort_combo.currentData() == level, (self.model_combo.currentText(), self.effort_combo.currentData(), level)


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
with tempfile.TemporaryDirectory() as d:
    settings = QtCore.QSettings(os.path.join(d, "preferences.ini"), QtCore.QSettings.IniFormat)
    prefs.QSettings = lambda *a:settings
    settings.setValue("of3d_reasoning_effort", "medium")
    settings.setValue("last_provider", "kimi_coding")
    settings.setValue("last_model", "k3.2-flash")
    p = Panel()
    p.check("auto")
    p._is_running = True
    p._display_run_effort(("kimi_coding", "k3.2-flash", "max"))
    assert "Max" in p.effort_combo.currentText() and not p.effort_combo.isEnabled()
    p._is_running = False
    p._display_run_effort(None)
    p.choose("max")
    p.select("kimi_coding", "k3.1-pro")
    assert p.effort_combo.findData("off") == -1
    p.check("auto")
    p.choose("low")
    p.select("of3d", "gpt-6.1-sol")
    p.check("medium")
    p.choose("xhigh")
    p.think_check.setChecked(False)
    p.select("of3d", "gpt-6.2-sol")
    p.check("medium")
    assert p.think_check.isChecked()
    p.select("siliconflow", "zai-org/GLM-5.3")
    assert p.effort_combo.isHidden() and p.effort_combo.count() == 0
    p.select("deepseek", "deepseek-v4-pro")
    p.choose("off")
    assert not p.think_check.isChecked()
    p.select("kimi_coding", "k3.2-flash")
    p.check("max")
    assert p.think_check.isChecked()
    p = Panel()
    p.check("max")
    p.select("kimi_coding", "k3.1-pro")
    p.check("low")
    p.select("of3d", "gpt-6.1-sol")
    p.check("xhigh")
    assert not p.think_check.isChecked()
    p.select("deepseek", "deepseek-v4-pro")
    p.check("off")
    assert not p.think_check.isChecked()
    p._retranslate_header()
    p.check("off")
    print("EFFORT_QT_OK", PYSIDE_VERSION, p.header.minimumSizeHint().width())

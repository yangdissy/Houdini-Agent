"""Selection-aware shortcuts must never treat a stale path as a confirmed target."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tests.test_plan_quality_runtime import _plan_data
from houdini_agent.core import scene_actions as actions
from houdini_agent.core.plan_mixin import PlanMixin
from houdini_agent.core.send_orchestrator_mixin import SendOrchestratorMixin
from houdini_agent.core.tool_execution_mixin import ToolExecutionMixin
from houdini_agent.ui.i18n import tr
from houdini_agent.utils.plan_manager import PlanManager, StalePlanTarget


def node(kind='attribwrangle', identity=12):
    n = Mock()
    n.path.return_value = '/obj/geo1/n{}'.format(identity)
    n.type.return_value.name.return_value = kind
    n.sessionId.return_value = identity
    return n


class SceneActionsTest(unittest.TestCase):
    def setUp(self):
        self.hou = Mock()
        self.n = node()
        self.hou.selectedNodes.return_value = (self.n,)
        self.selection = actions.capture_selection(self.hou)
        self.tab = Mock(_session_id='A', _agent_session_id=None, _main_thread_busy=False,
                        _conversation_history=[], _sessions={'A': {}}, _agent_mode=True, _plan_mode=False)
        self.tab._get_plan_manager.return_value.load_plan.return_value = None
        self.tab.client.has_api_key.return_value = True

    def test_idle_capture_is_bounded_and_does_not_touch_scene_data(self):
        self.n.cook.assert_not_called()
        self.n.geometry.assert_not_called()
        self.n.parm.assert_not_called()
        self.n.errors.assert_not_called()
        self.n.children.assert_not_called()
        self.hou.ui.paneTabs.assert_not_called()
        nodes = [node('box', i) for i in range(16)]
        self.hou.selectedNodes.return_value = nodes
        s = actions.capture_selection(self.hou)
        self.assertEqual((s.kind, len(s.targets), s.count), ('multi', 12, 16))
        nodes[-1].path.assert_not_called()
        with patch.object(actions, 'current_selection', return_value=s):
            self.assertFalse(actions.start_action(self.tab, s))
        self.tab._start_agent_run.assert_not_called()

    def test_actions_use_operator_types_not_names(self):
        for kind, expected in [('attribwrangle', 'vex'), ('labs::filecache::2.0', 'cache'),
                               ('pyrosolver::2.0', 'pyro'), ('popforce', 'pop'),
                               ('popwrangle', 'vex'), ('xform', 'node')]:
            self.n.type.return_value.name.return_value = kind
            self.assertEqual(actions.capture_selection(self.hou).kind, expected)

    def test_ambiguous_network_does_not_fall_back_to_first_editor(self):
        self.hou.selectedNodes.return_value = ()
        self.hou.ui.paneTabUnderCursor.return_value = None
        a, b = Mock(), Mock()
        for i, pane in enumerate((a, b)):
            pane.type.return_value = self.hou.paneTabType.NetworkEditor
            pane.pwd.return_value = node('geo', i)
        self.hou.ui.paneTabs.return_value = [a, b]
        self.assertIsNone(actions.capture_selection(self.hou))
        self.hou.ui.paneTabs.return_value = [a]
        self.assertEqual(actions.capture_selection(self.hou).kind, 'network')

    def test_local_inspection_uses_raw_text_only(self):
        self.hou.node.return_value = self.n
        self.n.errors.return_value = ('missing parenthesis',)
        self.n.warnings.return_value = ()
        self.n.inputConnections.return_value = self.n.outputConnections.return_value = ()
        self.n.parm.return_value.rawValue.return_value = '@P.x = 0;'
        text = actions.inspect_local(self.selection, self.hou, tr)
        self.assertIn('missing parenthesis', text)
        self.assertIn('@P.x', text)
        self.n.parm.return_value.eval.assert_not_called()
        self.n.cook.assert_not_called()

    def test_ask_and_retry_stay_read_only_even_from_agent(self):
        with patch.object(actions, 'current_selection', return_value=self.selection):
            self.assertTrue(actions.start_action(self.tab, self.selection))
            params = self.tab._start_agent_run.call_args.args[0]
            self.assertFalse(params['use_agent'] or params['plan_mode'] or params['use_web'])
            self.assertFalse(self.tab._start_agent_run.call_args.kwargs['inject_scene'])
            self.tab._latest_user_message.return_value = self.tab._conversation_history[-1]['content']
            SendOrchestratorMixin._retry_last_request(self.tab)
            self.assertEqual(self.tab._start_agent_run.call_args.args[0], params)
            self.tab._agent_session_id = 'A'
            self.tab._last_agent_params = params
            self.assertEqual(ToolExecutionMixin._registry_execution_mode(self.tab), 'ask')
        self.tab.input_edit.clear.assert_not_called()
        self.tab._clear_pending_images.assert_not_called()

    def test_changed_selection_busy_no_key_and_existing_plan_do_not_send(self):
        with patch.object(actions, 'current_selection', return_value=None) as read:
            self.tab._agent_session_id = 'B'
            self.assertFalse(actions.start_action(self.tab, self.selection))
            read.assert_not_called()
            self.tab._agent_session_id = None
            self.assertFalse(actions.start_action(self.tab, self.selection, 'fix'))
            read.return_value = self.selection
            self.tab._get_plan_manager.return_value.load_plan.return_value = {'status': 'draft'}
            self.assertFalse(actions.start_action(self.tab, self.selection, 'fix'))
            self.tab.client.has_api_key.return_value = False
            self.assertFalse(actions.start_action(self.tab, self.selection))
            self.tab._on_set_key.assert_called_once()
        self.assertEqual(self.tab._conversation_history, [])
        self.tab._start_agent_run.assert_not_called()

    def test_persisted_plan_rejects_replaced_target_and_old_card(self):
        with TemporaryDirectory() as tmp, patch.object(actions, 'current_selection', return_value=self.selection) as read:
            manager = PlanManager(Path(tmp))
            tab = self.tab
            tab._get_plan_manager.return_value = manager
            self.assertTrue(actions.start_action(tab, self.selection, 'fix compiler error'))
            tab._last_agent_params = tab._start_agent_run.call_args.args[0]
            self.assertTrue(tab._last_agent_params['plan_mode'])
            self.assertFalse(tab._last_agent_params['use_agent'])
            tab._agent_session_id = 'A'
            payload = dict(_plan_data(), selection_binding={'host': 'untrusted'})
            self.assertTrue(PlanMixin._handle_create_plan(tab, payload)['success'])
            plan = manager.load_plan('A')
            self.assertEqual(plan['selection_binding'], self.selection.binding())
            with self.assertRaises(StalePlanTarget):
                manager.confirm_plan('A')
            tab._agent_session_id = None
            tab._start_agent_run.reset_mock()
            self.n.sessionId.return_value = 999
            read.return_value = actions.capture_selection(self.hou)
            PlanMixin._on_plan_confirmed(tab, plan)
            tab._active_plan_viewer.set_confirmed.assert_not_called()
            read.return_value = self.selection
            PlanMixin._on_plan_confirmed(tab, dict(plan, plan_id='obsolete'))
            tab._start_agent_run.assert_not_called()
            self.assertEqual(manager.load_plan('A')['status'], 'draft')
            PlanMixin._on_plan_confirmed(tab, plan)
            self.assertEqual(manager.load_plan('A')['status'], 'confirmed')
            tab._start_agent_run.assert_called_once()

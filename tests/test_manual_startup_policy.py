import ast
from pathlib import Path
import unittest


class AutomaticPaperStartupPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / "main.py"
        cls.tree = ast.parse(source.read_text(encoding="utf-8"))
        app = next(
            node for node in cls.tree.body
            if isinstance(node, ast.ClassDef) and node.name == "FuturesAnalyzerApp"
        )
        cls.methods = {
            node.name: node for node in app.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    @classmethod
    def calls(cls, method_name):
        method = cls.methods[method_name]
        return {
            node.func.attr if isinstance(node.func, ast.Attribute)
            else node.func.id if isinstance(node.func, ast.Name)
            else ""
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
        }

    def test_startup_restores_saved_mode_and_schedules_connection_check(self):
        calls = self.calls("_on_start_unprotected")
        self.assertIn("_schedule_startup_connection_check", calls)
        self.assertIn("_resume_paper_monitor_if_requested", calls)
        self.assertNotIn("start_read_only_market_data", calls)
        self.assertNotIn("start_auto_paper_trader", calls)

    def test_saved_mode_supports_automatic_paper_and_read_only_choices(self):
        calls = self.calls("_resume_paper_monitor_if_requested")
        self.assertIn("load_market_monitor_intent", calls)
        self.assertIn("start_read_only_market_data", calls)
        self.assertIn("start_auto_paper_trader", calls)
        self.assertIn("schedule_once", calls)
        source = Path(__file__).resolve().parents[1] / "main.py"
        text = source.read_text(encoding="utf-8")
        self.assertIn('mode == "paper"', text)
        self.assertIn('mode == "read_only"', text)
        self.assertIn('mode == "paper_monitor"', text)
        self.assertIn('intent.get("mode") == "stopped"', text)

    def test_paper_engine_starts_as_paper_only_and_respects_explicit_stop(self):
        calls = self.calls("_resume_paper_monitor_if_requested")
        self.assertIn("start_auto_paper_trader", calls)
        source = Path(__file__).resolve().parents[1] / "main.py"
        text = source.read_text(encoding="utf-8")
        self.assertIn("entries_paused=False", text)
        self.assertIn('mode="stopped"', text)
        self.assertIn("هیچ سفارش واقعی ارسال نمی‌شود", text)

    def test_connection_check_does_not_start_market_workers(self):
        calls = self.calls("_schedule_startup_connection_check")
        self.assertIn("show_status", calls)
        self.assertNotIn("start_read_only_market_data", calls)
        self.assertNotIn("start_auto_paper_trader", calls)

    def test_resume_uses_saved_mode_helper_without_direct_worker_creation(self):
        calls = self.calls("on_resume")
        self.assertIn("_resume_paper_monitor_if_requested", calls)
        self.assertIn("_schedule_startup_connection_check", calls)
        self.assertNotIn("start_read_only_market_data", calls)
        self.assertNotIn("start_auto_paper_trader", calls)


if __name__ == "__main__":
    unittest.main()

import ast
from pathlib import Path
import unittest


class ManualStartupPolicyTests(unittest.TestCase):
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

    def test_startup_restores_read_only_collection_but_not_paper_engine(self):
        calls = self.calls("_on_start_unprotected")
        self.assertIn("_schedule_startup_connection_check", calls)
        self.assertIn("_resume_paper_monitor_if_requested", calls)
        self.assertNotIn("start_read_only_market_data", calls)
        self.assertNotIn("start_auto_paper_trader", calls)

    def test_saved_monitor_intent_restores_only_read_only_collection(self):
        calls = self.calls("_resume_paper_monitor_if_requested")
        self.assertIn("start_read_only_market_data", calls)
        self.assertNotIn("start_auto_paper_trader", calls)

    def test_connection_check_does_not_start_market_workers(self):
        calls = self.calls("_schedule_startup_connection_check")
        self.assertIn("show_status", calls)
        self.assertNotIn("start_read_only_market_data", calls)
        self.assertNotIn("start_auto_paper_trader", calls)

    def test_resume_restores_read_only_collection_without_starting_paper(self):
        calls = self.calls("on_resume")
        self.assertIn("start_read_only_market_data", calls)
        self.assertNotIn("start_auto_paper_trader", calls)


if __name__ == "__main__":
    unittest.main()

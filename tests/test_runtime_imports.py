import importlib
import unittest


class RuntimeImportTests(unittest.TestCase):
    def test_import_fast_agent_graph_module(self) -> None:
        module = importlib.import_module("src.agents.fast_agent.graph")
        self.assertIsNotNone(module)

    def test_import_api_main_module(self) -> None:
        module = importlib.import_module("src.api.main")
        self.assertIsNotNone(module)


if __name__ == "__main__":
    unittest.main()

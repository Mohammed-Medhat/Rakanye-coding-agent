import ast
import unittest
from pathlib import Path
from formatter import format_name

class Hidden(unittest.TestCase):
    def test_behavior(self):
        self.assertEqual(format_name(' ada ', ' LOVELACE '), 'Ada Lovelace')
        self.assertEqual(format_name('', 'x'), ' X')
    def test_private_helper_is_used(self):
        tree = ast.parse(Path('formatter.py').read_text(encoding='utf-8'))
        private_functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef) and node.name.startswith('_')}
        public = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'format_name')
        used = {node.id for node in ast.walk(public) if isinstance(node, ast.Name)}
        self.assertTrue(private_functions & used)

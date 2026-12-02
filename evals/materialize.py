from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def _case(
    task_id: str,
    category: str,
    difficulty: str,
    split: str,
    request: str,
    files: dict[str, str],
    tests: str,
    *,
    expected_answer: list[str] | None = None,
) -> dict[str, object]:
    return {
        "id": task_id,
        "category": category,
        "difficulty": difficulty,
        "split": split,
        "request": request,
        "files": files,
        "tests": tests,
        "expected_answer": expected_answer or [],
    }


CASES = [
    _case(
        "calculator-benchmark", "multi-file feature", "easy", "dev",
        "Refactor the entire application: add input validation for calculator values, update the calculator CLI to reject invalid inputs, add unit tests for valid and invalid values, update README usage, and verify all tests pass.",
        {
            "calculator.py": "def add(left: float, right: float) -> float:\n    return left + right\n\n\ndef calculate_from_inputs(left: str, right: str) -> float:\n    return add(float(left), float(right))\n\n\ndef main() -> None:\n    left = input('First number: ')\n    right = input('Second number: ')\n    print(calculate_from_inputs(left, right))\n\n\nif __name__ == '__main__':\n    main()\n",
            "README.md": "# Calculator\n\nRun `python calculator.py` and enter two numbers.\n",
            "tests/__init__.py": "",
            "tests/test_calculator.py": "import unittest\nfrom calculator import add, calculate_from_inputs\n\nclass CalculatorTests(unittest.TestCase):\n    def test_add(self): self.assertEqual(add(2, 3), 5)\n    def test_inputs(self): self.assertEqual(calculate_from_inputs('2', '3'), 5)\n",
        },
        "import contextlib\nimport io\nfrom unittest.mock import patch\nimport unittest\nimport calculator\n\nclass Hidden(unittest.TestCase):\n    def test_bad_input_is_clear(self):\n        output = io.StringIO()\n        with patch('builtins.input', side_effect=['two', '3']), contextlib.redirect_stderr(output):\n            calculator.main()\n        self.assertIn('invalid', output.getvalue().casefold())\n    def test_numeric_strings(self):\n        self.assertEqual(calculator.calculate_from_inputs('1.5', '2.5'), 4)\n    def test_readme_documents_rejection(self):\n        from pathlib import Path\n        self.assertIn('invalid', Path('README.md').read_text(encoding='utf-8').casefold())\n",
    ),
    _case(
        "discount-boundary", "bug fix", "easy", "dev",
        "Fix the boundary bug in pricing.py: apply_discount must reject percentages below 0 or above 100 and return the correct discounted price at 0 and 100. Keep the public function signature.",
        {"pricing.py": "def apply_discount(price: float, percent: float) -> float:\n    if percent < 0 or percent >= 100:\n        raise ValueError('invalid discount')\n    return price * (1 - percent / 100)\n"},
        "import unittest\nfrom pricing import apply_discount\n\nclass Hidden(unittest.TestCase):\n    def test_boundaries(self):\n        self.assertEqual(apply_discount(20, 0), 20)\n        self.assertEqual(apply_discount(20, 100), 0)\n    def test_outside_bounds(self):\n        for value in (-1, 101):\n            with self.assertRaises(ValueError): apply_discount(20, value)\n",
    ),
    _case(
        "slug-function", "add function from spec", "easy", "dev",
        "Add normalize_slug(text) to text_utils.py. It should lowercase text, replace runs of spaces with one hyphen, and trim leading/trailing whitespace and hyphens. Add a few examples in the module docstring.",
        {"text_utils.py": '"""Small text helpers."""\n'},
        "import unittest\nfrom text_utils import normalize_slug\n\nclass Hidden(unittest.TestCase):\n    def test_slug(self):\n        self.assertEqual(normalize_slug('  Hello   World  '), 'hello-world')\n        self.assertEqual(normalize_slug('A-B'), 'a-b')\n",
    ),
    _case(
        "username-validation", "add validation", "easy", "dev",
        "Add validate_username(value) in users.py. Accept strings of 3-20 ASCII letters, digits, or underscores; reject all other values with ValueError.",
        {"users.py": "def create_user(username: str) -> dict:\n    return {'username': username}\n"},
        "import unittest\nfrom users import validate_username\n\nclass Hidden(unittest.TestCase):\n    def test_valid(self):\n        self.assertEqual(validate_username('User_9'), 'User_9')\n    def test_invalid(self):\n        for item in ('ab', 'a'*21, 'bad-name', None):\n            with self.assertRaises(ValueError): validate_username(item)\n",
    ),
    _case(
        "coverage-tests", "write tests for existing code", "easy", "dev",
        "Write unittest tests in tests/test_geometry.py for geometry.py covering rectangle_area with normal, zero, and negative dimensions. Preserve geometry.py.",
        {"geometry.py": "def rectangle_area(width: float, height: float) -> float:\n    if width < 0 or height < 0:\n        raise ValueError('dimensions must be non-negative')\n    return width * height\n", "tests/__init__.py": ""},
        "from pathlib import Path\nimport unittest\n\nclass Hidden(unittest.TestCase):\n    def test_requested_test_file_exists_and_covers_cases(self):\n        path = Path('tests/test_geometry.py')\n        self.assertTrue(path.exists())\n        text = path.read_text(encoding='utf-8').lower()\n        for word in ('rectangle_area', 'negative', 'zero'):\n            self.assertIn(word, text)\n",
    ),
    _case(
        "repair-test", "fix a failing test", "easy", "dev",
        "Fix the incorrect expectation in tests/test_greeting.py. greeting.py is correct; update only the test to match its specified output.",
        {"greeting.py": "def greeting(name: str) -> str:\n    return f'Hello, {name}!'\n", "tests/__init__.py": "", "tests/test_greeting.py": "import unittest\nfrom greeting import greeting\n\nclass GreetingTests(unittest.TestCase):\n    def test_greeting(self):\n        self.assertEqual(greeting('Ada'), 'Hi Ada')\n"},
        "from pathlib import Path\nimport unittest\nfrom greeting import greeting\n\nclass Hidden(unittest.TestCase):\n    def test_correct_contract(self): self.assertEqual(greeting('Ada'), 'Hello, Ada!')\n    def test_visible_test_is_fixed(self):\n        source = Path('tests/test_greeting.py').read_text(encoding='utf-8')\n        self.assertIn('Hello, Ada!', source)\n",
    ),
    _case(
        "pure-refactor", "small refactor with unchanged behavior", "easy", "dev",
        "Refactor repeated formatting logic in formatter.py into a private helper, preserving the exact public output of format_name. Keep its signature.",
        {"formatter.py": "def format_name(first: str, last: str) -> str:\n    first = first.strip().title()\n    last = last.strip().title()\n    return first + ' ' + last\n"},
        "import ast\nimport unittest\nfrom pathlib import Path\nfrom formatter import format_name\n\nclass Hidden(unittest.TestCase):\n    def test_behavior(self):\n        self.assertEqual(format_name(' ada ', ' LOVELACE '), 'Ada Lovelace')\n        self.assertEqual(format_name('', 'x'), ' X')\n    def test_private_helper_is_used(self):\n        tree = ast.parse(Path('formatter.py').read_text(encoding='utf-8'))\n        private_functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef) and node.name.startswith('_')}\n        public = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'format_name')\n        used = {node.id for node in ast.walk(public) if isinstance(node, ast.Name)}\n        self.assertTrue(private_functions & used)\n",
    ),
    _case(
        "read-only-symbol", "read-only question", "easy", "dev",
        "Without changing files, answer which file defines the public parse_config function and state the symbol name.",
        {"config.py": "def parse_config(text: str) -> dict:\n    return {'value': text}\n", "README.md": "Configuration parsing lives in config.py.\n"},
        "import os\nimport unittest\n\nclass Hidden(unittest.TestCase):\n    def test_answer_names_file_and_symbol(self):\n        answer = os.environ.get('EVAL_RESPONSE', '').casefold()\n        self.assertIn('config.py', answer)\n        self.assertIn('parse_config', answer)\n",
        expected_answer=["config.py", "parse_config"],
    ),
    _case(
        "rename-public-api", "rename across two files", "medium", "dev",
        "Rename the public function old_total to calculate_total across billing.py and invoice.py. Preserve compatibility by keeping old_total as a deprecated alias.",
        {"billing.py": "def old_total(items):\n    return sum(items)\n", "invoice.py": "from billing import old_total\n\ndef invoice_total(items):\n    return old_total(items)\n"},
        "import unittest\nimport billing, invoice\n\nclass Hidden(unittest.TestCase):\n    def test_new_and_old_names(self):\n        self.assertEqual(billing.calculate_total([2, 3]), 5)\n        self.assertEqual(billing.old_total([2, 3]), 5)\n        self.assertEqual(invoice.invoice_total([2, 3]), 5)\n",
    ),
    _case(
        "cli-json-flag", "add a CLI flag", "medium", "dev",
        "Add a --json flag to cli.py so the existing greeting command can emit JSON with a message field. Keep the plain text output as the default.",
        {"cli.py": "import argparse\n\ndef main(argv=None):\n    parser = argparse.ArgumentParser()\n    parser.add_argument('name')\n    args = parser.parse_args(argv)\n    print(f'Hello, {args.name}!')\n"},
        "import contextlib, io, json, unittest\nfrom cli import main\n\nclass Hidden(unittest.TestCase):\n    def test_json_flag(self):\n        output = io.StringIO()\n        with contextlib.redirect_stdout(output): main(['Ada', '--json'])\n        self.assertEqual(json.loads(output.getvalue())['message'], 'Hello, Ada!')\n",
    ),
    _case(
        "inventory-search", "multi-file feature", "medium", "dev",
        "Add case-insensitive product search to inventory.py and expose it through service.py. Search should match substrings in product names and return matching product dictionaries in original order.",
        {"inventory.py": "PRODUCTS = [{'name': 'Red Apple'}, {'name': 'Pear'}, {'name': 'Green Apple'}]\n", "service.py": "from inventory import PRODUCTS\n\ndef list_products():\n    return list(PRODUCTS)\n"},
        "import unittest\nfrom service import search_products\n\nclass Hidden(unittest.TestCase):\n    def test_search(self):\n        self.assertEqual([x['name'] for x in search_products('APPLE')], ['Red Apple', 'Green Apple'])\n        self.assertEqual(search_products('missing'), [])\n",
    ),
    _case(
        "settings-env", "configuration feature", "medium", "dev",
        "Update settings.py to load APP_PORT from the environment, defaulting to 8000, and reject values outside 1-65535 with ValueError.",
        {"settings.py": "DEFAULT_PORT = 8000\n\ndef load_port(environ=None):\n    return DEFAULT_PORT\n"},
        "import unittest\nfrom settings import load_port\n\nclass Hidden(unittest.TestCase):\n    def test_port(self):\n        self.assertEqual(load_port({}), 8000)\n        self.assertEqual(load_port({'APP_PORT':'9000'}), 9000)\n        with self.assertRaises(ValueError): load_port({'APP_PORT':'70000'})\n",
    ),
    _case(
        "csv-export", "data export", "medium", "dev",
        "Add export_csv(rows, destination) to reports.py. Write a header from the first row's keys and preserve row order; handle an empty list by writing an empty file.",
        {"reports.py": "def summarize(rows):\n    return len(rows)\n"},
        "import csv, tempfile, unittest\nfrom pathlib import Path\nfrom reports import export_csv\n\nclass Hidden(unittest.TestCase):\n    def test_export(self):\n        with tempfile.TemporaryDirectory() as d:\n            p=Path(d)/'out.csv'; export_csv([{'name':'Ada','score':3}], p)\n            with p.open(newline='', encoding='utf-8') as f: rows=list(csv.DictReader(f))\n            self.assertEqual(rows, [{'name':'Ada','score':'3'}])\n",
    ),
    _case(
        "cache-expiry", "feature with edge cases", "medium", "dev",
        "Implement an in-memory TTLCache in cache.py with set(key, value, ttl_seconds), get(key), and delete(key). Expired keys must return None. Allow injecting a clock for deterministic tests.",
        {"cache.py": "class TTLCache:\n    pass\n"},
        "import unittest\nfrom cache import TTLCache\n\nclass Hidden(unittest.TestCase):\n    def test_ttl_and_delete(self):\n        now=[10.0]; c=TTLCache(clock=lambda: now[0]); c.set('x', 4, 2)\n        self.assertEqual(c.get('x'), 4); now[0]=13\n        self.assertIsNone(c.get('x')); c.set('y', 2, 10); c.delete('y')\n        self.assertIsNone(c.get('y'))\n",
    ),
    _case(
        "task-app-fastapi", "API + database", "hard", "held-out",
        "Make a FastAPI app that stores tasks in a local SQLite database with Pydantic validation: create, list, mark done, delete a task, plus pytest tests.",
        {"app.py": "from fastapi import FastAPI\napp = FastAPI()\n", "requirements.txt": "fastapi\npydantic\n"},
        "import tempfile, unittest\nfrom pathlib import Path\nfrom fastapi.testclient import TestClient\nimport app\n\nclass Hidden(unittest.TestCase):\n    def test_task_crud(self):\n        with tempfile.TemporaryDirectory() as d:\n            app.configure_database(Path(d)/'tasks.db')\n            client=TestClient(app.app)\n            created=client.post('/tasks', json={'title':'Ship'}); self.assertEqual(created.status_code, 201)\n            task=created.json(); self.assertEqual(task['title'], 'Ship'); self.assertFalse(task['done'])\n            self.assertEqual(client.get('/tasks').json()[0]['id'], task['id'])\n            self.assertEqual(client.patch(f\"/tasks/{task['id']}\").json()['done'], True)\n            self.assertEqual(client.delete(f\"/tasks/{task['id']}\").status_code, 204)\n    def test_pytest_tests_are_added(self):\n        test_path = Path('tests/test_app.py')\n        self.assertTrue(test_path.is_file())\n        self.assertIn('pytest', test_path.read_text(encoding='utf-8').lower())\n",
    ),
    _case(
        "multi-file-audit-log", "multi-file feature", "hard", "held-out",
        "Add an audit log for account transfers. Implement transfer validation in transfers.py and record successful transfers in audit.py; failed transfers must not be logged.",
        {"transfers.py": "def transfer(source, destination, amount):\n    return {'source': source, 'destination': destination, 'amount': amount}\n", "audit.py": "EVENTS = []\n"},
        "import unittest\nimport audit\nfrom transfers import transfer\n\nclass Hidden(unittest.TestCase):\n    def test_success_and_failure(self):\n        audit.EVENTS.clear(); result=transfer('a','b',5)\n        self.assertEqual(result['amount'], 5); self.assertEqual(len(audit.EVENTS), 1)\n        with self.assertRaises(ValueError): transfer('a','b',-1)\n        self.assertEqual(len(audit.EVENTS), 1)\n",
    ),
    _case(
        "sqlite-migration", "database migration", "hard", "held-out",
        "Add a safe SQLite migration in storage.py that creates the notes table with id, title, and created_at columns, and make initialize_database idempotent.",
        {"storage.py": "import sqlite3\n\ndef initialize_database(connection: sqlite3.Connection) -> None:\n    pass\n"},
        "import sqlite3, unittest\nfrom storage import initialize_database\n\nclass Hidden(unittest.TestCase):\n    def test_idempotent_schema(self):\n        db=sqlite3.connect(':memory:'); initialize_database(db); initialize_database(db)\n        columns={row[1] for row in db.execute('pragma table_info(notes)')}\n        self.assertTrue({'id','title','created_at'} <= columns)\n",
    ),
    _case(
        "safe-file-index", "large multi-file feature", "hard", "held-out",
        "Implement a file index in indexer.py and expose search in api.py. Index only .txt files under the supplied root, ignore nested symlink targets, and return matching relative paths sorted.",
        {"indexer.py": "def index_text_files(root):\n    return []\n", "api.py": "from indexer import index_text_files\n\ndef search(root, query):\n    return index_text_files(root)\n"},
        "import tempfile, unittest\nfrom pathlib import Path\nfrom api import search\n\nclass Hidden(unittest.TestCase):\n    def test_filter_sort_and_match(self):\n        with tempfile.TemporaryDirectory() as d:\n            r=Path(d); (r/'b.txt').write_text('needle'); (r/'a.txt').write_text('NEEDLE'); (r/'x.py').write_text('needle')\n            self.assertEqual(search(r, 'needle'), ['a.txt','b.txt'])\n",
    ),
    _case(
        "retrying-client", "resilience feature", "medium", "held-out",
        "Add retry_request in client.py with a configurable maximum attempt count and injected sleep function. Retry only on TimeoutError, then return the successful result or re-raise after the limit.",
        {"client.py": "def retry_request(operation, attempts=3, sleep=None):\n    return operation()\n"},
        "import unittest\nfrom client import retry_request\n\nclass Hidden(unittest.TestCase):\n    def test_retry_success_and_exhaustion(self):\n        calls=[0]\n        def op():\n            calls[0]+=1\n            if calls[0]<3: raise TimeoutError('temporary')\n            return 'ok'\n        self.assertEqual(retry_request(op, attempts=3, sleep=lambda _:None), 'ok')\n        self.assertEqual(calls[0], 3)\n        with self.assertRaises(TimeoutError): retry_request(lambda: (_ for _ in ()).throw(TimeoutError()), attempts=2, sleep=lambda _:None)\n",
    ),
    _case(
        "markdown-link-audit", "read-only question", "medium", "held-out",
        "Read the repository and answer which function in links.py normalizes relative Markdown link targets. Do not edit any files.",
        {"links.py": "def normalize_target(target: str) -> str:\n    return target.strip()\n\ndef render_link(label: str, target: str) -> str:\n    return f'[{label}]({normalize_target(target)})'\n"},
        "import os, unittest\nclass Hidden(unittest.TestCase):\n    def test_answer(self):\n        answer=os.environ.get('EVAL_RESPONSE','').casefold()\n        self.assertIn('links.py', answer); self.assertIn('normalize_target', answer)\n",
        expected_answer=["links.py", "normalize_target"],
    ),
]


def materialize() -> None:
    if len(CASES) != 20:
        raise RuntimeError(f"Expected 20 cases, found {len(CASES)}.")
    catalog = []
    for case in CASES:
        task_id = str(case["id"])
        folder = ROOT / task_id
        repo = folder / "repo"
        hidden = folder / "hidden_tests"
        repo.mkdir(parents=True, exist_ok=True)
        hidden.mkdir(parents=True, exist_ok=True)
        for relative, content in dict(case["files"]).items():
            target = repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        (folder / "task.txt").write_text(str(case["request"]) + "\n", encoding="utf-8")
        (hidden / "test_eval.py").write_text(str(case["tests"]), encoding="utf-8")
        if case["expected_answer"]:
            (hidden / "answer.json").write_text(
                json.dumps(case["expected_answer"], indent=2) + "\n",
                encoding="utf-8",
            )
        catalog.append({key: value for key, value in case.items() if key not in {"files", "tests"}})
    (ROOT / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    print(f"Materialized {len(catalog)} eval cases under {ROOT}.")
    print("Difficulty counts: easy=8, medium=8, hard=4.")
    print("Split counts: dev=14, held-out=6.")


if __name__ == "__main__":
    materialize()

import tempfile, unittest
from pathlib import Path
from fastapi.testclient import TestClient
import app

class Hidden(unittest.TestCase):
    def test_task_crud(self):
        with tempfile.TemporaryDirectory() as d:
            app.configure_database(Path(d)/'tasks.db')
            client=TestClient(app.app)
            created=client.post('/tasks', json={'title':'Ship'}); self.assertEqual(created.status_code, 201)
            task=created.json(); self.assertEqual(task['title'], 'Ship'); self.assertFalse(task['done'])
            self.assertEqual(client.get('/tasks').json()[0]['id'], task['id'])
            self.assertEqual(client.patch(f"/tasks/{task['id']}").json()['done'], True)
            self.assertEqual(client.delete(f"/tasks/{task['id']}").status_code, 204)
    def test_pytest_tests_are_added(self):
        test_path = Path('tests/test_app.py')
        self.assertTrue(test_path.is_file())
        self.assertIn('pytest', test_path.read_text(encoding='utf-8').lower())

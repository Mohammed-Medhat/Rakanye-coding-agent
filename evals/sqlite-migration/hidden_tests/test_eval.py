import sqlite3, unittest
from storage import initialize_database

class Hidden(unittest.TestCase):
    def test_idempotent_schema(self):
        db=sqlite3.connect(':memory:'); initialize_database(db); initialize_database(db)
        columns={row[1] for row in db.execute('pragma table_info(notes)')}
        self.assertTrue({'id','title','created_at'} <= columns)

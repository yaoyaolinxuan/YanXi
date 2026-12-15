import unittest

from scripts.check_submission import TITLE, blocked


class SubmissionRules(unittest.TestCase):
    def test_private_and_runtime_files(self):
        for path in (".env", "backend/.env.dev", "backend/lab/.local/run.py",
                     "draft.SQLITE3-wal", "db/app.db", "data/papers/notes.txt", ".demo/content",
                     "report.PDF", "secret.key", "snapshot.ZIP", "model.pt", "foo/.venv/a.exe"):
            with self.subTest(path=path):
                self.assertTrue(blocked(path))

    def test_contribution_paths(self):
        for path in (".env.example", "docs/开发与提交快速指南.md", "backend/models/loader.py",
                     "frontend/reading/reader.js", "tests/test_submission.py", "examples/results.csv"):
            with self.subTest(path=path):
                self.assertFalse(blocked(path))

    def test_title(self):
        self.assertTrue(TITLE.fullmatch("fix: 恢复滚动位置"))
        self.assertTrue(TITLE.fullmatch("docs(setup): 更新安装方法"))
        self.assertFalse(TITLE.fullmatch("随便改改"))
        self.assertFalse(TITLE.fullmatch("fix: "))

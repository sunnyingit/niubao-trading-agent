import tempfile
import unittest
from pathlib import Path

from app.tools.tushare_client import mask_token, write_token_file


class TushareTokenFileTest(unittest.TestCase):
    def test_mask_hides_the_middle(self):
        self.assertEqual(mask_token(""), "")
        self.assertEqual(mask_token("shortkey"), "已配置")
        self.assertEqual(mask_token("abcd1234wxyz"), "abcd…wxyz")

    def test_write_replaces_only_the_token_line(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text("LLM_MODEL=demo\nTUSHARE_TOKEN=old\n", encoding="utf-8")
            write_token_file(path, "new-token")
            text = path.read_text(encoding="utf-8")
            self.assertIn("LLM_MODEL=demo", text)
            self.assertIn("TUSHARE_TOKEN=new-token", text)
            self.assertNotIn("old", text)
            write_token_file(path, "")
            self.assertNotIn("TUSHARE_TOKEN", path.read_text(encoding="utf-8"))

    def test_token_cannot_contain_a_newline(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                write_token_file(Path(folder) / ".env", "a\nb")


if __name__ == "__main__":
    unittest.main()

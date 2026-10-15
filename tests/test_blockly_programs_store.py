import os
import tempfile
import unittest

from HttpServer.mylib import blockly_programs


class BlocklyProgramsStoreTests(unittest.TestCase):
    def test_list_is_newest_first_and_only_python(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            blockly_programs.save_program("older.py", "older", root=temp_dir)
            blockly_programs.save_program("newer.py", "newer", root=temp_dir)
            os.utime(f"{temp_dir}/older.py", (1, 1))
            os.utime(f"{temp_dir}/newer.py", (2, 2))
            with open(f"{temp_dir}/ignored.txt", "w", encoding="utf-8") as stream:
                stream.write("ignored")
            self.assertEqual(
                [item["name"] for item in blockly_programs.list_programs(temp_dir)],
                ["newer.py", "older.py"],
            )

    def test_second_save_requires_overwrite(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            blockly_programs.save_program("demo.py", "first", root=temp_dir)
            with self.assertRaises(FileExistsError):
                blockly_programs.save_program("demo.py", "second", root=temp_dir)
            blockly_programs.save_program("demo.py", "second", overwrite=True, root=temp_dir)
            self.assertEqual(blockly_programs.get_program("demo.py", temp_dir), "second")

    def test_delete_leaves_empty_list(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            blockly_programs.save_program("demo.py", "content", root=temp_dir)
            blockly_programs.delete_program("demo.py", temp_dir)
            self.assertEqual(blockly_programs.list_programs(temp_dir), [])

    def test_rejects_traversal_and_non_python_names(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            for filename in ("..\\x.py", "../x.py", "x.txt", ".py"):
                with self.assertRaises(ValueError):
                    blockly_programs.save_program(filename, "content", root=temp_dir)


if __name__ == "__main__":
    unittest.main()

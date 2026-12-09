import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from code2livedeck.cli import main


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "presentation"

    def test_prompt_file_uses_packaged_resources_and_key_environment(self):
        prompt = Path(self.temp.name) / "request.txt"
        prompt.write_bytes("中文 presentation\r\n".encode())
        observed = {}

        def complete(messages, schemas):
            observed.update(messages=messages, schemas=schemas)
            return {"content": "Done"}

        with patch("code2livedeck.cli.Client", return_value=complete) as client, patch.dict(os.environ, {"MY_MODEL_KEY": "test-secret"}), contextlib.redirect_stdout(io.StringIO()):
            status = main(["--prompt-file", str(prompt), "--output", str(self.output), "--api-key-env", "MY_MODEL_KEY"])
        self.assertEqual(status, 0)
        self.assertEqual(observed["messages"][1]["content"], "中文 presentation\r\n")
        self.assertEqual({tool["function"]["name"] for tool in observed["schemas"]}, {"read_file", "write_file", "edit", "bash", "vision_analyze", "image_generate"})
        self.assertEqual(client.call_args.args[2], "test-secret")
        self.assertTrue((self.output / "runtime/render_deck.py").is_file())

    def test_existing_output_is_never_overwritten(self):
        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("keep")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
            main(["--prompt", "test", "--output", str(self.output)])
        self.assertEqual(result.exception.code, 2)
        self.assertEqual(marker.read_text(), "keep")

    def test_resume_requires_a_real_saved_task(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["--prompt", "test", "--output", str(self.output), "--resume"])
        self.assertFalse(self.output.exists())

    def test_resume_changed_prompt_fails_before_network(self):
        with patch("code2livedeck.cli.Client", return_value=lambda *_: {"content": "Done"}), contextlib.redirect_stdout(io.StringIO()):
            main(["--prompt", "original", "--output", str(self.output)])
        with patch("code2livedeck.cli.Client") as client, contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["--prompt", "changed", "--output", str(self.output), "--resume"])
        client.assert_not_called()

    def test_missing_prompt_file_fails_before_creating_output(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["--prompt-file", str(self.output / "missing"), "--output", str(self.output)])
        self.assertFalse(self.output.exists())

    def test_empty_or_conflicting_prompt_is_rejected(self):
        for args in [["--prompt", " "], ["--prompt", "x", "--prompt-file", "x.txt"]]:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main([*args, "--output", str(self.output)])


if __name__ == "__main__":
    unittest.main()

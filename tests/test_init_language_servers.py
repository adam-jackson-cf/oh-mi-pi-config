from __future__ import annotations

import os
import unittest

import pytest
from test_init import InitCase, git

from guardrails.commands.init import lsp

pytestmark = pytest.mark.seam

# A language server speaking just enough LSP over stdio: it asks the client for configuration
# (which the client must answer) before it answers a references query with one location.
FAKE_SERVER = """import json, sys

def read():
    length = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        if not line.strip():
            break
        name, _, value = line.decode().partition(":")
        if name.lower() == "content-length":
            length = int(value)
    return json.loads(sys.stdin.buffer.read(length))

def send(message):
    body = json.dumps({"jsonrpc": "2.0", **message}).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\\r\\n\\r\\n" % len(body) + body)
    sys.stdout.buffer.flush()

while True:
    message = read()
    method = message.get("method")
    if method == "initialize":
        send({"id": message["id"], "result": {"capabilities": {"referencesProvider": True}}})
    elif method == "textDocument/references":
        send({"id": "ask", "method": "workspace/configuration", "params": {"items": [{}]}})
        answer = read()
        assert answer.get("id") == "ask" and answer.get("result") == [None], answer
        uri = message["params"]["textDocument"]["uri"]
        span = {"start": message["params"]["position"], "end": message["params"]["position"]}
        send({"id": message["id"], "result": [{"uri": uri, "range": span}]})
    elif method == "shutdown":
        send({"id": message["id"], "result": None})
    elif method == "exit":
        sys.exit(0)
"""


class LspTests(InitCase):
    def test_missing_server_is_a_setup_gap_unless_allowed(self) -> None:
        code, output = self.init(allow_missing_lsp=False)
        assert code == 1
        assert "CONFIG.complete" in output
        assert "pyright-langserver is not on PATH" in output
        code, output = self.init("--allow-missing-lsp")
        assert code == 0, output
        assert "allowed by --allow-missing-lsp" in output

    def test_detects_each_language_pack_by_its_source_files(self) -> None:
        self.write("tsconfig.json", "{}")
        self.write("web/app.ts", "export const app = 1;\n")
        self.write("cmd/tool/main.go", "package main\n\nfunc main() {}\n")
        self.write(".githooks/pre-commit", "#!/usr/bin/env bash\nexec make check\n")
        git(self.repo, "add", ".githooks/pre-commit")
        stacks, unlisted = lsp.detect(self.repo)
        assert unlisted == []
        assert [stack.server for stack in stacks] == [
            "pyright-langserver",
            "typescript-language-server",
            "gopls",
            "bash-language-server",
        ]
        (self.repo / "scripts/build.py").unlink()
        (self.repo / "web/app.ts").unlink()
        assert [stack.name for stack in lsp.detect(self.repo)[0]] == ["go", "shell"], (
            "a marker file alone brings no language pack"
        )

    def test_repo_without_stack_records_no_server(self) -> None:
        (self.repo / "scripts/build.py").unlink()
        code, output = self.init()
        assert code == 0, output
        assert "lsp" not in self.draft()["tests"]["command_notes"]
        assert "lsp: no language pack with a language server" in output


class CanaryTests(InitCase):
    def install_server(self, body: str) -> None:
        server = self.executable("pyright-langserver", body)
        self.use_path(server.parent, os.environ["PATH"])

    def test_canary_queries_a_symbol_from_the_repo(self) -> None:
        self.write(
            "src/target/core.py", "import os\n\n\ndef total(values):\n    return 1\n"
        )
        self.install_server(FAKE_SERVER)
        code, output = self.init()
        assert code == 0, output
        assert (
            "canary ok: references src/target/core.py:4 total -> 1 locations" in output
        )

    def test_server_that_exits_fails_even_when_missing_servers_are_allowed(
        self,
    ) -> None:
        self.install_server("import sys\nsys.exit(97)\n")
        code, output = self.init("--allow-missing-lsp")
        assert code == 1
        assert "CONFIG.complete" in output
        assert "failed the canary: the server exited (code 97)" in output

    def test_server_that_never_answers_fails_within_the_time_limit(self) -> None:
        self.install_server("import time\ntime.sleep(30)\n")
        code, output = self.init("--lsp-timeout", "0.1")
        assert code == 1
        assert "no answer to initialize before the time limit" in output


if __name__ == "__main__":
    unittest.main()

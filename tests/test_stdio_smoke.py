import asyncio
import sys
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class TestStdioSmoke(unittest.IsolatedAsyncioTestCase):
    async def test_tools_list_over_stdio(self):
        # A real client: it keeps the server's input open until the answer is there. When the input
        # ends, the server drops any answer it hasn't sent yet.
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "overleaf_mcp.server"],
            env={
                "OVERLEAF_TOKEN": "smoke-test-token",
                "PROJECT_ID": "0123456789abcdef01234567",
            },
        )
        async with (
            asyncio.timeout(30),
            stdio_client(server) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools

        self.assertEqual(
            {tool.name for tool in tools},
            {
                "list_files",
                "read_file",
                "write_file",
                "edit_file",
                "sync_project",
                "find_project",
                "create_project",
                "label_version",
                "compile_project",
            },
        )


if __name__ == "__main__":
    unittest.main()

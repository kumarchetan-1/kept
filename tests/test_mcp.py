import asyncio

from app.mcp_server import TOOL_NAMES, mcp


def test_mcp_tool_list_includes_required_tools():
    tools = asyncio.run(mcp.list_tools())
    names = {tool.name for tool in tools}
    assert set(TOOL_NAMES) <= names
    assert names >= {"inspect_url", "download_url", "inspect_batch", "download_batch"}

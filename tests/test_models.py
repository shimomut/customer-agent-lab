"""Prompt caching on every Bedrock model the lab builds."""

from customer_agent_lab.models import bedrock_model

TOOLS = [{"name": "run", "description": "d", "inputSchema": {"json": {"type": "object"}}}]


def _request(model_id: str) -> dict:
    model = bedrock_model(model_id, region_name="us-west-2")
    messages = [
        {"role": "user", "content": [{"text": "hi"}]},
        {
            "role": "assistant",
            "content": [{"toolUse": {"toolUseId": "t", "name": "run", "input": {}}}],
        },
        {
            "role": "user",
            "content": [{"toolResult": {"toolUseId": "t", "content": [{"text": "o"}]}}],
        },
    ]
    return model.format_request(messages, TOOLS, system_prompt_content=[{"text": "SYS"}])


def test_cache_points_after_tools_system_and_latest_turn():
    for model_id in ("us.anthropic.claude-opus-5-5", "us.anthropic.claude-sonnet-5-5"):
        r = _request(model_id)
        assert "cachePoint" in r["toolConfig"]["tools"][-1]
        assert "cachePoint" in r["system"][-1]
        assert "cachePoint" in r["messages"][-1]["content"][-1]

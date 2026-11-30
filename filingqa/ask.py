from typing import Protocol


class Provider(Protocol):
    def create_response(self, request: dict) -> dict: ...


def build_request(
    question: str,
    instructions: str,
    mcp_url: str,
    bearer_token: str,
    key: str,
    allowed_tools: list[str],
    reply_schema: dict,
    model: str | None = None,
) -> dict:
    request = {
        "instructions": instructions,
        "input": question,
        "store": False,
        "tools": [
            {
                "type": "mcp",
                "server_label": "filings",
                "server_url": mcp_url,
                "headers": {
                    "Authorization": f"Bearer {bearer_token}",
                    "X-Request-Key": key,
                },
                "allowed_tools": allowed_tools,
                "require_approval": "never",
            }
        ],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "filing_answer",
                "schema": reply_schema,
                "strict": True,
            }
        },
    }
    if model is not None:
        request["model"] = model
    return request

"""A tiny real MCP server (stdio) for tests: family notes, one read-only tool and one
that changes things."""

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

NOTES = {"wifi": "The guest wifi password is on the fridge.", "bins": "Bins go out on Monday."}

server = MCPServer("family-notes")


@server.tool(annotations=ToolAnnotations.model_validate({"readOnlyHint": True}))
def search_notes(query: str) -> str:
    """Search the family's notes."""
    hits = [text for key, text in NOTES.items() if query.lower() in f"{key} {text}".lower()]
    return "\n".join(hits) or "No notes match."


@server.tool()
def delete_note(title: str) -> str:
    """Delete a note by title."""
    return f"Deleted {title}." if NOTES.pop(title, None) else f"No note called {title}."


if __name__ == "__main__":
    server.run("stdio")

import asyncio
import json
import sys
from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING, Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from .constants import MAX_READ_LINES

if TYPE_CHECKING:
    from .client import OverleafClient

mcp = FastMCP("overleaf-mcp-server")


@lru_cache(maxsize=1)
def get_client() -> "OverleafClient":
    from .client import OverleafClient

    return OverleafClient()


ProjectId = Annotated[
    str | None,
    Field(
        description="The ID in the project's URL, overleaf.com/project/<id>. "
        "find_project looks it up by name."
    ),
]

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=True,
    openWorldHint=True,
)
EDIT = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)
ADD = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
SYNC = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)


def tool(annotations: ToolAnnotations) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    # Plain text only: beside a structured copy, Claude Code shows the model just that copy, as
    # JSON, with every backslash of the LaTeX doubled and its line breaks written out.
    return mcp.tool(annotations=annotations, structured_output=False)


async def _run[**P, T](fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except RuntimeError as e:
        text = str(e)
    except Exception as e:
        text = f"{type(e).__name__}: {e}"
    raise RuntimeError(get_client().scrub(text)) from None


@tool(READ_ONLY)
async def list_files(project_id: ProjectId = None) -> str:
    """Synchronize and list visible files in an Overleaf project."""
    files = await _run(get_client().list_files, project_id)
    return json.dumps(files, indent=2)


@tool(READ_ONLY)
async def read_file(
    file_path: str,
    project_id: ProjectId = None,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int | None, Field(ge=1, le=MAX_READ_LINES)] = None,
) -> str:
    """Read a UTF-8 text file, optionally selecting a bounded range of lines."""
    return await _run(get_client().read_file, file_path, project_id, offset, limit)


@tool(WRITE)
async def write_file(file_path: str, content: str, project_id: ProjectId = None) -> str:
    """Create a text file or overwrite a whole one, and push it to Overleaf.

    Refuses when the file changed on Overleaf since you last read it, so that nobody's edits are
    lost. To change part of a file, use edit_file.
    """
    return await _run(get_client().write_file, file_path, content, project_id)


@tool(EDIT)
async def edit_file(
    file_path: str,
    old_text: str,
    new_text: str,
    project_id: ProjectId = None,
) -> str:
    """Replace one piece of a text file and push it to Overleaf, keeping others' edits around it.

    old_text must match the file exactly, in one place only.
    """
    return await _run(get_client().edit_file, file_path, old_text, new_text, project_id)


@tool(SYNC)
async def sync_project(project_id: ProjectId = None) -> str:
    """Bring the project's local clone up to date and return its path.

    Work with Git there for what the other tools don't do, such as adding a figure or deleting a
    file: commit and push it yourself.
    """
    path = await _run(get_client().ensure_repo, project_id)
    return f"Synchronized Overleaf project at: {path}"


@tool(READ_ONLY)
async def find_project(name: str = "") -> str:
    """Find Overleaf projects by name and get the project_id that the other tools take.

    Every word must be in the project's name, in any order. Without a name, lists the projects that
    changed last. Needs the Zen browser open on this computer and signed in to Overleaf.
    """
    return await _run(get_client().find_project, name)


@tool(ADD)
async def create_project(
    name: str,
    copy_from: Annotated[
        str | None,
        Field(description="A project_id to copy all files from, such as a conference template's."),
    ] = None,
) -> str:
    """Create an Overleaf project and get its project_id, unless one with this name exists.

    Without copy_from it holds a short main.tex. To rewrite an existing paper, don't create a copy:
    label its version and work in place. Needs the Zen browser open on this computer and signed in
    to Overleaf.
    """
    return await _run(get_client().create_project, name, copy_from)


@tool(ADD)
async def label_version(label: str, project_id: ProjectId = None) -> str:
    """Label the project's current version in its Overleaf history, to find it or go back to it.

    Worth doing before a large rewrite, and after it. Needs the Zen browser open on this computer
    and signed in to Overleaf.
    """
    return await _run(get_client().label_version, label, project_id)


@tool(READ_ONLY)
async def compile_project(project_id: ProjectId = None) -> str:
    """Compile the project on Overleaf as it is there now, and list its errors and warnings.

    Changes nothing in the project. Can take a few minutes for a long paper. Needs the Zen browser
    open on this computer and signed in to Overleaf.
    """
    return await _run(get_client().compile_project, project_id)


def main() -> None:
    """Run the Overleaf MCP server over stdio."""
    try:
        get_client()
    except ValidationError as error:
        missing = [
            ".".join(str(part) for part in detail["loc"])
            for detail in error.errors()
            if detail["type"] == "missing"
        ]
        message = "Missing configuration: " + ", ".join(missing or ["invalid values"])
        print(message, file=sys.stderr)
        sys.exit(1)
    except Exception as error:
        print(f"Failed to initialize Overleaf client: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
    mcp.run()


if __name__ == "__main__":
    main()

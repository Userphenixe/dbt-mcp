"""MCP server for isolated dbt workspaces."""

import logging
import re
import shutil
import subprocess
import tempfile
import uuid

from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

import asyncio
import os
import stat
import hashlib

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


# --------------------------------------------------
# Logging
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("dbt-mcp")


# --------------------------------------------------
# MCP Server
# --------------------------------------------------

mcp = FastMCP("dbt MCP")


# --------------------------------------------------
# Configuration
# --------------------------------------------------

REPOSITORY_URL = os.environ.get("DBT_REPOSITORY_URL")
BASE_BRANCH = os.environ.get("DBT_BASE_BRANCH", "main")

if not REPOSITORY_URL:
    raise EnvironmentError(
        "DBT_REPOSITORY_URL environment variable must be set."
    )

WORKSPACES_DIR = (
    Path(tempfile.gettempdir()) / "dbt-mcp-workspaces"
)


# --------------------------------------------------
# Tools
# --------------------------------------------------

@mcp.tool
def create_workspace(ticket_id: str) -> dict:
    """
    Create an isolated dbt workspace for a Jira ticket.

    The tool:
    1. Clones the configured dbt Git repository.
    2. Creates a unique temporary workspace.
    3. Creates a dedicated Git branch for the ticket.
    4. Verifies that the repository contains a dbt project.
    5. Returns the workspace identifier.
    """

    if not re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", ticket_id):
        raise ToolError("Invalid Jira ticket ID")

    workspace_id = f"{ticket_id}-{uuid.uuid4().hex}"

    WORKSPACES_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    workspace = WORKSPACES_DIR / workspace_id

    logger.info(
        "Creating workspace ticket=%s workspace=%s",
        ticket_id,
        workspace_id,
    )

    try:
        # Clone the dbt repository.

        subprocess.run(
            [
                "git",
                "clone",
                "--branch",
                BASE_BRANCH,
                "--single-branch",
                "--",
                REPOSITORY_URL,
                str(workspace),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )

        # Verify the dbt project.

        if not (workspace / "dbt_project.yml").is_file():
            raise ToolError(
                "dbt_project.yml not found in repository"
            )

        if not (workspace / "models").is_dir():
            raise ToolError(
                "models directory not found in repository"
            )

        # Create the ticket branch.

        subprocess.run(
            [
                "git",
                "checkout",
                "-b",
                ticket_id,
            ],
            cwd=workspace,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )

        logger.info(
            "Workspace created successfully: %s",
            workspace_id,
        )

        return {
            "success": True,
            "ticket_id": ticket_id,
            "workspace_id": workspace_id,
            "repository_url": REPOSITORY_URL,
            "base_branch": BASE_BRANCH,
            "branch": ticket_id,
            "workspace_path": str(workspace),
        }

    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        OSError,
        ToolError,
    ) as exc:

        logger.error(
            "Workspace creation failed: %s",
            exc,
        )

        # Remove incomplete workspace.

        if workspace.exists():
            shutil.rmtree(workspace)

        raise ToolError(
            f"Failed to create workspace: {exc}"
        ) from exc

@mcp.tool
def pull_workspace(workspace_id: str) -> dict:
    """
    Update an isolated dbt workspace from the remote main branch.

    The tool:
    1. Resolves the workspace.
    2. Verifies the Git repository and ticket branch.
    3. Refuses to update a workspace with local changes.
    4. Fetches the latest remote main branch.
    5. Fast-forwards the ticket branch when possible.
    """

    # Validate workspace ID.

    match = re.fullmatch(
        r"([A-Z][A-Z0-9]*-\d+)-([a-f0-9]{32})",
        workspace_id,
    )

    if not match:
        raise ToolError("Invalid workspace ID")

    ticket_id = match.group(1)

    workspace = WORKSPACES_DIR / workspace_id

    if not workspace.is_dir():
        raise ToolError("Workspace not found")

    if not (workspace / ".git").exists():
        raise ToolError("Git repository not found")

    def run_git(*args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=workspace,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )

        return result.stdout.strip()

    try:
        # Verify current branch.

        branch = run_git(
            "branch",
            "--show-current",
        )

        if branch != ticket_id:
            raise ToolError(
                f"Unexpected branch: {branch}"
            )

        # Refuse to overwrite local changes.

        status = run_git(
            "status",
            "--porcelain",
            "--untracked-files=all",
        )

        if status:
            raise ToolError(
                "Workspace contains uncommitted changes"
            )

        # Fetch latest main.

        run_git(
            "fetch",
            "origin",
            BASE_BRANCH,
        )

        # Fast-forward only. Never create an automatic merge commit.

        run_git(
            "merge",
            "--ff-only",
            "FETCH_HEAD",
        )

        logger.info(
            "Workspace updated successfully: %s",
            workspace_id,
        )

        return {
            "success": True,
            "workspace_id": workspace_id,
            "ticket_id": ticket_id,
            "branch": branch,
            "base_branch": BASE_BRANCH,
            "message": "Workspace updated successfully",
        }

    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        OSError,
    ) as exc:
        logger.error(
            "Workspace pull failed: %s",
            exc,
        )

        raise ToolError(
            f"Failed to pull workspace: {exc}"
        ) from exc

@mcp.tool
def list_dbt_files(workspace_id: str) -> dict:
    """
    List SQL and YAML files in an isolated dbt workspace.

    Only files inside the models directory are returned.
    """

    # Validate workspace ID.

    if not re.fullmatch(
        r"[A-Z][A-Z0-9]*-\d+-[a-f0-9]{32}",
        workspace_id,
    ):
        raise ToolError("Invalid workspace ID")

    # Resolve workspace.

    workspace = WORKSPACES_DIR / workspace_id

    if not workspace.is_dir():
        raise ToolError("Workspace not found")

    if not (workspace / ".git").exists():
        raise ToolError("Git repository not found")

    # Resolve models directory.

    models_dir = (workspace / "models").resolve()

    if not models_dir.is_dir():
        raise ToolError("dbt models directory not found")

    # Allowed dbt file extensions.

    allowed_extensions = {".sql", ".yml", ".yaml"}

    files = []

    try:
        # Recursively list dbt files.

        for path in models_dir.rglob("*"):

            if not path.is_file():
                continue

            if path.suffix.lower() not in allowed_extensions:
                continue

            # Prevent access outside models directory.

            resolved_path = path.resolve()

            if not resolved_path.is_relative_to(models_dir):
                continue

            # Return paths relative to the dbt project root.

            relative_path = resolved_path.relative_to(
                workspace.resolve()
            )

            files.append(relative_path.as_posix())

        files.sort()

        logger.info(
            "Listed %d dbt files workspace=%s",
            len(files),
            workspace_id,
        )

        return {
            "success": True,
            "workspace_id": workspace_id,
            "count": len(files),
            "files": files,
        }

    except OSError as exc:
        raise ToolError(
            f"Failed to list dbt files: {exc}"
        ) from exc

@mcp.tool
def get_dbt_file_content(
    workspace_id: str,
    file_path: str,
) -> str:
    """
    Read the content of a dbt file from an isolated workspace.

    Only SQL and YAML files inside the models directory
    are accessible.
    """

    # Validate workspace ID.

    if not re.fullmatch(
        r"[A-Z][A-Z0-9]*-\d+-[a-f0-9]{32}",
        workspace_id,
    ):
        raise ToolError("Invalid workspace ID")

    # Resolve workspace.

    workspace = (WORKSPACES_DIR / workspace_id).resolve()

    if not workspace.is_dir():
        raise ToolError("Workspace not found")

    if not (workspace / ".git").exists():
        raise ToolError("Git repository not found")

    # Resolve models directory.

    models_dir = (workspace / "models").resolve()

    if not models_dir.is_dir():
        raise ToolError("dbt models directory not found")

    # Resolve requested file.

    target = (workspace / file_path).resolve()

    # Prevent access outside models directory.

    if not target.is_relative_to(models_dir):
        raise ToolError(
            "Access outside models directory forbidden"
        )

    # Validate file extension.

    allowed_extensions = {".sql", ".yml", ".yaml"}

    if target.suffix.lower() not in allowed_extensions:
        raise ToolError("Unsupported file extension")

    # Verify file exists.

    if not target.is_file():
        raise ToolError("File not found")

    try:
        content = target.read_text(encoding="utf-8")

        logger.info(
            "Read dbt file workspace=%s path=%s",
            workspace_id,
            file_path,
        )

        return content

    except (OSError, UnicodeError) as exc:
        raise ToolError(
            f"Failed to read dbt file: {exc}"
        ) from exc

@mcp.tool
def write_dbt_file_content(
    workspace_id: str,
    file_path: str,
    content: str,
) -> dict:
    """
    Create or update a dbt SQL/YAML file in an isolated workspace.

    Only files inside the models directory are writable.
    Line endings are normalized to LF.
    """

    # Validate workspace ID.

    if not re.fullmatch(
        r"[A-Z][A-Z0-9]*-\d+-[a-f0-9]{32}",
        workspace_id,
    ):
        raise ToolError("Invalid workspace ID")

    # Resolve workspace.

    workspace = (WORKSPACES_DIR / workspace_id).resolve()

    if not workspace.is_dir():
        raise ToolError("Workspace not found")

    if not (workspace / ".git").is_dir():
        raise ToolError("Git repository not found")

    # Resolve models directory.

    models_dir = (workspace / "models").resolve()

    if not models_dir.is_dir():
        raise ToolError("dbt models directory not found")

    # Validate file path.

    if not file_path or not file_path.strip():
        raise ToolError("File path cannot be empty")

    target = (workspace / file_path).resolve()

    # Prevent access outside models directory.

    if not target.is_relative_to(models_dir):
        raise ToolError(
            "Access outside models directory forbidden"
        )

    # Validate extension.

    allowed_extensions = {".sql", ".yml", ".yaml"}

    if target.suffix.lower() not in allowed_extensions:
        raise ToolError("Unsupported file extension")

    # Normalize line endings.

    normalized_content = (
        content.replace("\r\n", "\n")
        .replace("\r", "\n")
    )

    try:
        # Create parent directories if necessary.

        target.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        # Write file using LF line endings.

        with target.open(
            mode="w",
            encoding="utf-8",
            newline="\n",
        ) as file:
            file.write(normalized_content)

        logger.info(
            "Wrote dbt file workspace=%s path=%s",
            workspace_id,
            file_path,
        )

        return {
            "success": True,
            "workspace_id": workspace_id,
            "file_path": target.relative_to(
                workspace
            ).as_posix(),
            "message": "File written successfully",
        }

    except (OSError, UnicodeError) as exc:
        raise ToolError(
            f"Failed to write dbt file: {exc}"
        ) from exc

@mcp.tool
async def compile_workspace(
    workspace_id: str,
    node_selection: str | None = None,
) -> dict:
    """
    Compile a dbt workspace using the official dbt Labs MCP server.

    The official MCP server runs in an isolated Python environment.
    """

    # Validate workspace ID.

    if not re.fullmatch(
        r"[A-Z][A-Z0-9]*-\d+-[a-f0-9]{32}",
        workspace_id,
    ):
        raise ToolError("Invalid workspace ID")

    # Resolve workspace.

    workspace = (WORKSPACES_DIR / workspace_id).resolve()

    if not workspace.is_dir():
        raise ToolError("Workspace not found")

    if not (workspace / ".git").exists():
        raise ToolError("Git repository not found")

    if not (workspace / "dbt_project.yml").is_file():
        raise ToolError("dbt_project.yml not found")

    # Locate the official dbt MCP executable.

    executable = shutil.which("dbt-mcp")

    if executable is None:
        raise ToolError("Official dbt MCP executable not found")

    # Configure the official MCP for this workspace.

    env = os.environ.copy()

    env["DBT_PROJECT_DIR"] = str(workspace)
    env["DBT_MCP_ENABLE_DBT_CLI"] = "true"

    logger.info(
        "Compiling workspace=%s selection=%s",
        workspace_id,
        node_selection,
    )

    try:
        params = StdioServerParameters(
            command=executable,
            args=[],
            env=env,
        )

        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:

                await session.initialize()

                result = await session.call_tool(
                    "compile",
                    arguments={
                        "node_selection": node_selection,
                    },
                )

                output = [
                block.model_dump(mode="json")
                for block in result.content
            ]

            text_output = "\n".join(
                block.text
                for block in result.content
                if block.type == "text"
            )

            error_detected = (
                result.is_error
                or "[ERROR]" in text_output
                or "Runtime Error" in text_output
                or "Compilation Error" in text_output
            )

            return {
                "success": not error_detected,
                "workspace_id": workspace_id,
                "node_selection": node_selection,
                "validation": "compile",
                "result": output,
            }

    except Exception as exc:
        logger.exception(
            "Compilation failed workspace=%s",
            workspace_id,
        )

        raise ToolError(
            f"Failed to compile workspace: {exc}"
        ) from exc

@mcp.tool
def commit_workspace_changes(workspace_id: str) -> dict:
    """Commit dbt changes in an isolated workspace."""

    match = re.fullmatch(
        r"([A-Z][A-Z0-9]*-\d+)-[a-f0-9]{32}",
        workspace_id,
    )

    if not match:
        raise ToolError("Invalid workspace ID")

    ticket_id = match.group(1)
    workspace = (WORKSPACES_DIR / workspace_id).resolve()

    if not workspace.is_dir():
        raise ToolError("Workspace not found")

    if not (workspace / ".git").is_dir():
        raise ToolError("Git repository not found")

    def run_git(*args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=workspace,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        # rstrip only: a leading space is meaningful in `git status --porcelain`
        # (" M file"); stripping it truncated the path of modified files.
        return result.stdout.rstrip()

    try:
        branch = run_git("branch", "--show-current")

        if branch != ticket_id:
            raise ToolError(f"Unexpected Git branch: {branch}")

        # Reject pre-staged changes.
        if run_git("diff", "--cached", "--name-only", "-z"):
            raise ToolError("Git index must be clean before commit")

        status = run_git(
            "-c",
            "core.quotePath=false",
            "status",
            "--porcelain",
            "--untracked-files=all",
            "-z",
        )

        files = []
        models_dir = (workspace / "models").resolve()

        entries = status.split("\0")
        i = 0

        while i < len(entries):
            entry = entries[i]
            i += 1

            if not entry:
                continue

            code = entry[:2]
            file_path = entry[3:]

            if "R" in code or "C" in code:
                raise ToolError("Renames and copies are not supported")

            if "D" in code:
                raise ToolError("File deletion is not supported")

            target = (workspace / file_path).resolve()

            if (
                not target.is_relative_to(models_dir)
                or target.suffix.lower() not in {".sql", ".yml", ".yaml"}
                or not target.is_file()
            ):
                raise ToolError(f"Unauthorized file: {file_path}")

            files.append(file_path)

        if not files:
            raise ToolError("No changes to commit")

        run_git("add", "--", *files)

        staged = run_git(
            "-c",
            "core.quotePath=false",
            "diff",
            "--cached",
            "--name-only",
            "-z",
        )

        staged_files = {
            path for path in staged.split("\0") if path
        }

        if staged_files != set(files):
            raise ToolError("Unexpected staged files")

                # Create Git commit.
        commit_message = f"Commit from MCP for ticket {ticket_id}"

        run_git(
            "-c", "user.name=dbt Agent",
            "-c", "user.email=dbt-agent@noreply.com",
            "commit",
            "-m",
            commit_message,
        )

        commit_sha = run_git("rev-parse", "HEAD")

        logger.info(
            "Workspace committed ticket=%s commit=%s",
            ticket_id,
            commit_sha,
        )

        return {
            "success": True,
            "workspace_id": workspace_id,
            "ticket_id": ticket_id,
            "branch": branch,
            "commit_sha": commit_sha,
            "files": files,
            "message": "Changes committed successfully",
        }

    except ToolError:
        raise

    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        OSError,
    ) as exc:
        raise ToolError(
            f"Failed to commit workspace: {exc}"
        ) from exc

      

@mcp.tool
def push_git_commits(workspace_id: str) -> dict:
    """Push committed changes to the remote ticket branch."""

    match = re.fullmatch(
        r"([A-Z][A-Z0-9]*-\d+)-[a-f0-9]{32}",
        workspace_id,
    )

    if not match:
        raise ToolError("Invalid workspace ID")

    ticket_id = match.group(1)
    workspace = (WORKSPACES_DIR / workspace_id).resolve()

    if not workspace.is_dir():
        raise ToolError("Workspace not found")

    if not (workspace / ".git").is_dir():
        raise ToolError("Git repository not found")

    def run_git(*args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=workspace,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        return result.stdout.strip()

    try:
        # Verify current branch.

        branch = run_git("branch", "--show-current")

        if branch != ticket_id:
            raise ToolError(
                f"Unexpected Git branch: {branch}"
            )

        # Verify clean workspace.

        status = run_git(
            "status",
            "--porcelain",
            "--untracked-files=all",
        )

        if status:
            raise ToolError(
                "Workspace contains uncommitted changes"
            )

        # Verify configured remote.

        remote_url = run_git(
            "remote",
            "get-url",
            "--push",
            "origin",
        )

        if remote_url != REPOSITORY_URL:
            raise ToolError(
                f"Unexpected Git remote: {remote_url}"
            )

        # Get local commit.

        local_sha = run_git("rev-parse", "HEAD")

        # Verify remote branch does not already exist.

        remote_branch = run_git(
            "ls-remote",
            "--heads",
            "origin",
            f"refs/heads/{ticket_id}",
        )

        if remote_branch:
            raise ToolError(
                f"Remote branch already exists: {ticket_id}"
            )

        # Publish ticket branch.
        # No force push.

        run_git(
            "push",
            "origin",
            f"HEAD:refs/heads/{ticket_id}",
        )

        # Verify published commit.

        remote_result = run_git(
            "ls-remote",
            "--heads",
            "origin",
            f"refs/heads/{ticket_id}",
        )

        if not remote_result:
            raise ToolError(
                "Push completed but remote branch was not found"
            )

        remote_sha = remote_result.split()[0]

        if remote_sha != local_sha:
            raise ToolError(
                "Remote commit does not match local commit"
            )

        logger.info(
            "Push successful ticket=%s commit=%s",
            ticket_id,
            local_sha,
        )

        return {
            "success": True,
            "workspace_id": workspace_id,
            "ticket_id": ticket_id,
            "branch": ticket_id,
            "commit_sha": local_sha,
            "remote": remote_url,
            "message": "Changes pushed successfully",
        }

    except ToolError:
        raise

    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        OSError,
    ) as exc:
        raise ToolError(
            f"Failed to push Git commits: {exc}"
        ) from exc


def _remove_readonly(func, path, exc_info):
    """Allow deletion of read-only files on Windows."""

    if not isinstance(exc_info[1], PermissionError):
        raise exc_info[1]

    os.chmod(path, stat.S_IWRITE)
    func(path)

@mcp.tool
def delete_workspace(workspace_id: str) -> dict:
    """
    Delete an isolated dbt workspace.

    The operation is idempotent:
    deleting an already deleted workspace is successful.
    """

    # Validate workspace ID.

    if not re.fullmatch(
        r"[A-Z][A-Z0-9]*-\d+-[a-f0-9]{32}",
        workspace_id,
    ):
        raise ToolError("Invalid workspace ID")

    # Resolve workspace directory.

    workspaces_root = WORKSPACES_DIR.resolve()
    workspace = workspaces_root / workspace_id

    # Ensure the workspace belongs to the managed directory.

    if workspace.parent != workspaces_root:
        raise ToolError("Invalid workspace location")

    # Idempotent deletion.

    if not workspace.exists() and not workspace.is_symlink():
        return {
            "success": True,
            "workspace_id": workspace_id,
            "message": "Workspace already deleted or does not exist",
        }

    # Reject symbolic links.

    if workspace.is_symlink():
        raise ToolError("Symbolic link workspace is forbidden")

    if not workspace.is_dir():
        raise ToolError("Workspace path is not a directory")

    # Verify that this is a managed dbt Git workspace.

    if not (workspace / ".git").is_dir():
        raise ToolError("Git repository not found")

    if not (workspace / "dbt_project.yml").is_file():
        raise ToolError("dbt_project.yml not found")

    try:
        shutil.rmtree(
        workspace,
        onerror=_remove_readonly,
    )

        logger.info(
            "Workspace deleted successfully: %s",
            workspace_id,
        )

        return {
            "success": True,
            "workspace_id": workspace_id,
            "message": "Workspace deleted successfully",
        }

    except OSError as exc:
        raise ToolError(
            f"Failed to delete workspace: {exc}"
        ) from exc
# --------------------------------------------------
# MCP Entry Point
# --------------------------------------------------

if __name__ == "__main__":
    mcp.run(
        transport="http",
        host="0.0.0.0",
        port=8080,
    )
"""Harbor adapter: installs Desk into the trial's main machine and runs it on the instruction.

    PYTHONPATH=<project root> harbor run -p tasks -a desk.harbor_agent:Desk -m openai/gpt-6.2-astra ...
Version 2 = same agent + lessons: set DESK_LESSONS=<path to lessons.md> on the host.
"""
import json
import os
import shlex
from pathlib import Path

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

HERE = Path(__file__).parent


class Desk(BaseInstalledAgent):
    capabilities = AgentCapabilities(mcp_servers=True, atif=True)

    @staticmethod
    def name() -> str:
        return "desk"

    @classmethod
    def check_model_credentials(cls, connection, *, kwargs, env, explicit_env=None):
        if not os.environ.get("OPENAI_API_KEY"):
            raise ValueError("Desk needs OPENAI_API_KEY in the environment")

    def get_version_command(self) -> str | None:
        return None

    async def install(self, environment: BaseEnvironment) -> None:
        await self.exec_as_root(environment, command="mkdir -p /opt/desk && chmod 755 /opt/desk")
        await environment.upload_file(HERE / "desk_run.py", "/opt/desk/desk_run.py")
        lessons = os.environ.get("DESK_LESSONS")
        if lessons and Path(lessons).exists():
            await environment.upload_file(lessons, "/opt/desk/lessons.md")
        await self.exec_as_root(
            environment,
            command="python3 -m pip install -q --disable-pip-version-check --root-user-action=ignore "
            "'openai-agents==0.27.0' httpx",
            timeout_sec=300,
        )

    def populate_context_post_run(self, context: AgentContext) -> None:
        pass

    @with_prompt_template
    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        model = (self.model_name or "openai/gpt-6.2-astra").split("/", 1)[-1]
        mcp = [{"name": s.name, "url": s.url} for s in self.mcp_servers if s.url]
        env = {
            "OPENAI_API_KEY": os.environ["OPENAI_API_KEY"],
            "DESK_MODEL": model,
            "DESK_MCP": json.dumps(mcp),
            "DESK_LESSONS": "/opt/desk/lessons.md" if os.environ.get("DESK_LESSONS") else "",
            "DESK_HARD_CAP": os.environ.get("DESK_HARD_CAP", "5000"),
            "OPENAI_AGENTS_DISABLE_TRACING": "1",
            "DESK_EVENTS_URL": os.environ.get("DESK_EVENTS_URL", ""),
            "DESK_LIMITS": os.environ.get("DESK_LIMITS", ""),  # live mode only; empty = the built-in limits
            "DESK_WEEK_LEFT": os.environ.get("DESK_WEEK_LEFT", ""),
        }
        await self.exec_as_agent(
            environment,
            command=f"mkdir -p /logs/agent && python3 /opt/desk/desk_run.py {shlex.quote(instruction)} "
            "2>&1 | tee /logs/agent/desk.txt",
            env=env,
            cwd="/workspace",
        )

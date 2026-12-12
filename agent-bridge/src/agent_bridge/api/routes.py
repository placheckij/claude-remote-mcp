"""HTTP routes; each one hands its request to one of the app's services."""

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request

from agent_bridge.agents.errors import ProjectNotFound
from agent_bridge.agents.lifecycle import Lifecycle
from agent_bridge.agents.policy.projects import Projects
from agent_bridge.agents.prompter import Prompter
from agent_bridge.agents.roster import Roster
from agent_bridge.api.schemas import (
    AgentSummary,
    HostInfo,
    KeysRequest,
    Output,
    ProjectFolder,
    PromptRequest,
    PromptResult,
    RenamedAgent,
    RenameRequest,
    StartedAgent,
    StartRequest,
    WaitRequest,
)

router = APIRouter()


def get_projects(request: Request) -> Projects:
    return request.app.state.services.projects


def get_roster(request: Request) -> Roster:
    return request.app.state.services.roster


def get_prompter(request: Request) -> Prompter:
    return request.app.state.services.prompter


def get_lifecycle(request: Request) -> Lifecycle:
    return request.app.state.services.lifecycle


ProjectsDep = Annotated[Projects, Depends(get_projects)]
RosterDep = Annotated[Roster, Depends(get_roster)]
PrompterDep = Annotated[Prompter, Depends(get_prompter)]
LifecycleDep = Annotated[Lifecycle, Depends(get_lifecycle)]
# herdr pane ids, e.g. "w1:p1" or "w1F:p1". Anything else, notably a leading "-" that herdr
# would read as an option, is refused before it reaches the CLI.
AgentId = Annotated[str, Path(pattern=r"^w[0-9A-Za-z]+:p[0-9A-Za-z]+$")]


@router.get("/info")
async def info(roster: RosterDep) -> HostInfo:
    return await roster.info()


# A path, so a name with "/" in it reaches the lookup and is refused like any other.
@router.get("/projects/{name:path}")
async def find_project(name: str, projects: ProjectsDep) -> ProjectFolder:
    # In a thread: resolving a folder on a slow or network mount would block every request.
    folder = await asyncio.to_thread(projects.find, name)
    if folder is None:
        raise ProjectNotFound(f"There is no project named {name!r}.")
    return ProjectFolder(cwd=str(folder))


@router.get("/agents")
async def list_agents(roster: RosterDep) -> list[AgentSummary]:
    return await roster.list_agents()


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: AgentId, roster: RosterDep) -> AgentSummary:
    return await roster.get_agent(agent_id)


@router.get("/agents/{agent_id}/output")
async def read_output(
    agent_id: AgentId,
    roster: RosterDep,
    lines: Annotated[int, Query(ge=1, le=500)] = 40,
    source: Literal["visible", "recent", "recent-unwrapped"] | None = None,
) -> Output:
    return await roster.read_output(agent_id, lines, source)


@router.post("/agents/{agent_id}/prompt")
async def prompt(
    agent_id: AgentId, body: PromptRequest, prompter: PrompterDep
) -> PromptResult:
    prompted = await prompter.prompt(
        agent_id,
        body.text,
        body.timeout_s,
        body.lines,
        sender=body.sender,
        message_type=body.message_type,
    )
    return PromptResult.from_prompted(prompted)


@router.post("/agents/{agent_id}/wait")
async def wait(
    agent_id: AgentId, body: WaitRequest, prompter: PrompterDep
) -> PromptResult:
    prompted = await prompter.wait(
        agent_id, body.timeout_s, body.lines, body.expect_change
    )
    return PromptResult.from_prompted(prompted)


@router.post("/agents/{agent_id}/keys", status_code=204)
async def send_keys(
    agent_id: AgentId, body: KeysRequest, prompter: PrompterDep
) -> None:
    await prompter.send_keys(agent_id, body.keys)


@router.post("/agents", status_code=201)
async def start_agent(body: StartRequest, lifecycle: LifecycleDep) -> StartedAgent:
    return await lifecycle.start_agent(
        body.name,
        body.account,
        project=body.project,
        remote_control=body.remote_control,
    )


@router.patch("/agents/{agent_id}")
async def rename_agent(
    agent_id: AgentId,
    body: RenameRequest,
    lifecycle: LifecycleDep,
    prompter: PrompterDep,
) -> RenamedAgent:
    renamed, label = await lifecycle.rename_agent(agent_id, body.name)
    session = await prompter.rename_session(agent_id, label)
    return RenamedAgent(**renamed.model_dump(), label=label, session_renamed=session)


@router.delete("/agents/{agent_id}", status_code=204)
async def stop_agent(agent_id: AgentId, lifecycle: LifecycleDep) -> None:
    await lifecycle.stop_agent(agent_id)

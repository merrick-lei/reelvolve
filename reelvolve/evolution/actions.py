"""Actions available to the improvement agent inside its workspace."""

from openhands.sdk.tool import Action
from pydantic import Field


class StartFromAction(Action):
    ref: str = Field(description="A node or draft listed in lineage/starting_points.json.")


class WriteFileAction(Action):
    path: str
    content: str


class DigestAction(Action):
    task: str | None = None


class FramesAction(Action):
    video: str = Field(description="parent:<task>:final, :proxy or :both, or <experiment>:<kind>.")
    times: list[float] | None = None
    crop: dict | None = None


class ExperimentsAction(Action):
    requests: list[dict] = Field(
        description="One to eight development experiment requests.", min_length=1, max_length=8
    )


class RescoreAction(Action):
    ref: str


class WebSearchAction(Action):
    query: str


class WebFetchAction(Action):
    url: str


class NoArguments(Action):
    pass


TOOLS = {
    "start_from": (
        StartFromAction,
        "Switch the starting program once before edits or experiments.",
    ),
    "write_file": (
        WriteFileAction,
        "Write a UTF-8 file under f/ or skills_draft/, or a round note.",
    ),
    "digest": (DigestAction, "Read development evidence for one task or the round overview."),
    "frames": (FramesAction, "Inspect a proxy, a final video or both at matching relative times."),
    "experiments": (
        ExperimentsAction,
        "Run development experiments or compare the current candidate with the parent.",
    ),
    "rescore": (RescoreAction, "Retrieve the saved judgment of a parent run or experiment."),
    "web_search": (WebSearchAction, "Search the configured research service for public sources."),
    "web_fetch": (WebFetchAction, "Read a public source through the configured research service."),
    "run_f_tests": (NoArguments, "Compile the candidate and execute its tests in isolation."),
    "budget": (NoArguments, "Show remaining calls, experiment counts and time."),
    "submit": (
        NoArguments,
        "Verify and freeze one candidate. Fix any reported errors before retrying.",
    ),
}

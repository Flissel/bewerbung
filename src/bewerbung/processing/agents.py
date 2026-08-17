"""Tool-less AutoGen boundary for validated processing contracts."""

from __future__ import annotations

from typing import Generic, Protocol, TypeVar

from autogen_agentchat.agents import AssistantAgent
from autogen_agentchat.messages import StructuredMessage
from autogen_core.models import ChatCompletionClient
from pydantic import BaseModel


T_co = TypeVar("T_co", bound=BaseModel, covariant=True)
T = TypeVar("T", bound=BaseModel)


class StructuredAgent(Protocol[T_co]):
    """A model-independent agent returning one validated contract."""

    async def run_structured(self, task: str) -> T_co: ...


class AgentOutputError(RuntimeError):
    """The model did not return the required structured contract."""


class AutoGenStructuredAgent(Generic[T]):
    """Create a fresh, tool-less AutoGen agent for every request."""

    tool_count = 0

    def __init__(
        self,
        name: str,
        system_message: str,
        output_type: type[T],
        model_client: ChatCompletionClient,
        *,
        owns_model_client: bool = False,
    ) -> None:
        self._name = name
        self._system_message = system_message
        self._output_type = output_type
        self._model_client = model_client
        self._owns_model_client = owns_model_client

    async def run_structured(self, task: str) -> T:
        failed = False
        output: T | None = None
        try:
            agent = AssistantAgent(
                name=self._name,
                system_message=self._system_message,
                model_client=self._model_client,
                tools=None,
                workbench=None,
                handoffs=None,
                output_content_type=self._output_type,
                reflect_on_tool_use=False,
                max_tool_iterations=1,
            )
            result = await agent.run(task=task)
            if not result.messages:
                raise TypeError("Agent returned no messages.")
            message = result.messages[-1]
            if not isinstance(message, StructuredMessage):
                raise TypeError("Agent returned a non-structured message.")
            content = message.content
            if type(content) is not self._output_type:
                raise TypeError("Agent returned an unexpected structured type.")
            output = content
        except Exception:
            failed = True

        if failed or output is None:
            sanitized_cause = RuntimeError("Agent execution failed.")
            raise AgentOutputError("Agent output is unavailable.") from sanitized_cause
        return output

    async def close(self) -> None:
        """Close the model client only when this adapter owns it."""

        if self._owns_model_client:
            await self._model_client.close()


def build_autogen_agent(
    name: str,
    system_message: str,
    output_type: type[T],
    model_client: ChatCompletionClient,
) -> AutoGenStructuredAgent[T]:
    """Build a non-owning adapter around an injected model client."""

    return AutoGenStructuredAgent(name, system_message, output_type, model_client)

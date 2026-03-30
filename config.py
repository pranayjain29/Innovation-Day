"""
config.py
---------
Centralised configuration and Vertex AI / LiteLLM bootstrap.
All runtime knobs live here; nothing is hard-coded in business logic.
"""

import os
import litellm

from dotenv import load_dotenv
from agents import Agent, ModelSettings
from agents.extensions.models.litellm_model import LitellmModel
from agents import AgentOutputSchema

load_dotenv()

# ---------------------------------------------------------------------------
# Vertex AI settings (must be set in .env or environment)
# ---------------------------------------------------------------------------
VERTEX_PROJECT: str = os.environ["VERTEX_PROJECT"]
VERTEX_LOCATION: str = os.environ.get("VERTEX_LOCATION", "us-central1")
VERTEX_MODEL: str = os.environ.get("VERTEX_MODEL", "gemini-3-flash-preview")

# Agent behaviour
AGENT_TEMPERATURE: float = 0.2          # Deterministic – audit work demands consistency


# ---------------------------------------------------------------------------
# LiteLLM / Vertex AI bootstrap  (idempotent, called once on import)
# ---------------------------------------------------------------------------

def _configure_litellm_vertex() -> None:
    """
    Configure LiteLLM to use Vertex AI with service account credentials.
    Called once at module load. Idempotent.
    """
    if not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
        candidate = "google_credentials.json"
        if os.path.exists(candidate):
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = os.path.abspath(candidate)

    litellm.vertex_project  = VERTEX_PROJECT
    litellm.vertex_location = VERTEX_LOCATION
    litellm.suppress_debug_info = True


_configure_litellm_vertex()


def build_vertex_agent(
    name: str,
    instructions: str,
    output_type: type,
    tools: list,
    temperature: float = AGENT_TEMPERATURE,
) -> Agent:
    """
    Create an Agent backed by Vertex AI Gemini via LiteLLM.

    Args:
        name         : display name for logs
        instructions : system prompt
        output_type  : Pydantic model class for structured output
        tools        : list of @function_tool callables
        temperature  : 0.0 = deterministic, 1.0 = creative

    Returns:
        Agent instance ready for Runner.run_sync(agent, user_msg)
    """
    model = LitellmModel(
        model=f"vertex_ai/{VERTEX_MODEL}",
    )

    return Agent(
        name=name,
        instructions=instructions,
        output_type=AgentOutputSchema(output_type, strict_json_schema=False),
        model=model,
        tools=tools,
        model_settings=ModelSettings(
            temperature=temperature,
            include_usage=True,
        ),
    )

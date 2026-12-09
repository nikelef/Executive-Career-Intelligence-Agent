from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field


class Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supporting_evidence: list[str] = Field(max_length=20)
    relevant_experience: list[str] = Field(max_length=20)
    mandatory_gaps: list[str] = Field(max_length=20)
    transferable_qualifications: list[str] = Field(max_length=20)
    missing_information: list[str] = Field(max_length=20)
    uncertainty: str = Field(max_length=1500)
    recommended_next_action: str = Field(max_length=1500)


@dataclass
class Reply:
    content: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class Provider(Protocol):
    async def evaluate(self, model: str, instruction: str, payload: str) -> Reply: ...

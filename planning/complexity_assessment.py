from typing import Literal

from pydantic import BaseModel, Field


Decision = Literal["execute", "decompose", "investigate", "ask_user"]


class PlanningPolicy(BaseModel):
    max_complexity_score: int = Field(default=15, ge=6, le=30)
    max_expected_files: int = Field(default=3, ge=1)
    max_decomposition_depth: int = Field(default=4, ge=1)
    max_subtasks: int = Field(default=10, ge=1)
    max_replanning_attempts: int = Field(default=3, ge=0)

    def recommend(
        self,
        assessment: "ComplexityAssessment",
        expected_file_count: int = 0,
    ) -> Decision:
        if assessment.decision in {"ask_user", "investigate"}:
            return assessment.decision
        if assessment.uncertainty == 5:
            return "ask_user"
        if assessment.uncertainty == 4:
            return "investigate"
        if (
            assessment.decision == "decompose"
            or assessment.total_score > self.max_complexity_score
            or expected_file_count > self.max_expected_files
        ):
            return "decompose"
        return "execute"


class ComplexityAssessment(BaseModel):
    scope: int = Field(ge=1, le=5)
    dependencies: int = Field(ge=1, le=5)
    reasoning: int = Field(ge=1, le=5)
    uncertainty: int = Field(ge=1, le=5)
    novelty: int = Field(ge=1, le=5)
    verification: int = Field(ge=1, le=5)

    explanation: str

    decision: Literal[
        "execute",
        "decompose",
        "investigate",
        "ask_user"
    ]

    @property
    def total_score(self) -> int:
        return (
            self.scope
            + self.dependencies
            + self.reasoning
            + self.uncertainty
            + self.novelty
            + self.verification
        )
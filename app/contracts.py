"""Contrats internes communs aux lots Docker, incidents et analyse IA.

Les types restent volontairement simples pour rendre les frontières explicites.
Tous les horodatages échangés et persistés sont ISO 8601 en UTC.
"""

from typing import Literal, TypedDict


class Incident(TypedDict, total=False):
    id: str
    host_id: str
    container_id: str
    container_name: str
    image: str
    detected_at: str
    event_type: str
    previous_state: str
    current_state: str
    exit_code: int | None
    container_error: str
    oom_killed: bool
    finished_at: str
    evidence: list[str]
    log_excerpt: str


class Hypothesis(TypedDict):
    text: str
    confidence: Literal["low", "medium", "high"]


class AnalysisResult(TypedDict):
    summary: str
    observed_facts: list[str]
    hypotheses: list[Hypothesis]
    recommended_checks: list[str]
    limitations: list[str]
    provider: str
    model: str
    generated_at: str


class Analyzer:
    """Interface attendue d'un analyseur déterministe ou d'un fournisseur IA."""

    def analyze(self, incident_context: Incident) -> AnalysisResult:
        raise NotImplementedError

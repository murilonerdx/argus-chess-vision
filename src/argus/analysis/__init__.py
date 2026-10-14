"""Análise automática de partidas (PGN) com o Stockfish e plano de treino pelos pontos fracos.

* ``game_report``: uma partida → avaliação, qualidade, fase e categoria de erro de cada lance.
* ``batch``: vários jogos (filtro por jogador), cache por posição e agregados (fase, categoria,
  abertura, tendência de precisão, piores momentos).
* ``training``: recomendações em pt-BR e exercícios criados a partir dos erros.
* ``export``: relatório em Markdown e HTML.
"""

from __future__ import annotations

from argus.analysis.batch import (
    BatchReport,
    analyze_games,
    analyze_pgn_file,
    analyze_pgn_text,
    read_games,
)
from argus.analysis.export import export_report, report_html, report_markdown
from argus.analysis.game_report import (
    AnalysisCache,
    ErrorCategory,
    GameReport,
    MoveAnalysis,
    Phase,
    analyze_game,
    classify_phase,
)
from argus.analysis.training import TrainingPlan, estimate_rating, training_plan

__all__ = [
    "AnalysisCache",
    "BatchReport",
    "ErrorCategory",
    "GameReport",
    "MoveAnalysis",
    "Phase",
    "TrainingPlan",
    "analyze_game",
    "analyze_games",
    "analyze_pgn_file",
    "analyze_pgn_text",
    "classify_phase",
    "estimate_rating",
    "export_report",
    "read_games",
    "report_html",
    "report_markdown",
    "training_plan",
]

"""
Методика присвоения индекса приоритета ж/д объектам (экспертная).

Источник: Горюхов В. А. Методика присвоения индекса приоритета железнодорожным объектам
при планировании восстановительных работ // Инновационная железная дорога… : сб. ст.
VII междунар. науч.-практ. конф. СПб.; Петергоф, 2024. С. 165–175.

Эксперты ставят каждому критерию балл (больше балл — важнее критерий).
Дальше: суммы баллов -> матрица бинарных сравнений c_ij (3.2) ->
удельные веса ∂_i (3.3) -> коэффициент конкордации Кендалла W (3.4, 3.5) ->
индекс приоритета (1 — самый важный).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# W выше этого порога — мнения экспертов согласованы
W_THRESHOLD: float = 0.5


@dataclass(frozen=True)
class Criterion:
    key: str
    title: str
    role: str  # barrier | node
    feature: str  # cargo | labor


# Критерии финального этапа методики (метод Дельфи, табл. 3.4), в порядке K1'..K4'
FINAL_CRITERIA: tuple[Criterion, ...] = (
    Criterion("K1", "Барьерный объект с максимальной грузонапряжённостью", "barrier", "cargo"),
    Criterion("K2", "Узловой объект с максимальной грузонапряжённостью", "node", "cargo"),
    Criterion("K3", "Барьерный объект с максимальной трудоёмкостью восстановления", "barrier", "labor"),
    Criterion("K4", "Узловой объект с максимальной трудоёмкостью восстановления", "node", "labor"),
)

# Баллы 8 экспертов из табл. 3.4: строка — эксперт, столбец — критерий K1'..K4'
DEFAULT_SCORES: list[list[int]] = [
    [4, 2, 3, 1],
    [3, 1, 4, 2],
    [4, 2, 3, 1],
    [4, 3, 2, 1],
    [3, 2, 4, 1],
    [4, 2, 3, 1],
    [3, 1, 4, 2],
    [4, 3, 2, 1],
]


def validate_scores(scores: list[list[float]]) -> None:
    if not scores:
        raise ValueError("Нет оценок экспертов")
    n: int = len(scores[0])
    if n < 2:
        raise ValueError("Нужно минимум два критерия")
    for index, row in enumerate(scores, start=1):
        if len(row) != n:
            raise ValueError(f"У эксперта {index} число оценок не совпадает с числом критериев")


def rank_sums(scores: list[list[float]]) -> list[float]:
    """Сумма баллов по каждому критерию (столбцу)."""
    validate_scores(scores)
    return [sum(row[j] for row in scores) for j in range(len(scores[0]))]


def comparison_matrix(sums: list[float]) -> list[list[int]]:
    """(3.2) c_ij = 1, если K_i предпочтительнее K_j (сумма баллов больше), иначе 0."""
    n: int = len(sums)
    return [[1 if i != j and sums[i] > sums[j] else 0 for j in range(n)] for i in range(n)]


def specific_weights(matrix: list[list[int]]) -> list[float]:
    """(3.3) ∂_i = Σ_j c_ij / Σ_i Σ_j c_ij."""
    row_sums: list[int] = [sum(row) for row in matrix]
    total: int = sum(row_sums)
    if total == 0:
        return [1 / len(matrix)] * len(matrix)
    return [value / total for value in row_sums]


def kendall_w(scores: list[list[float]]) -> float:
    """(3.4)-(3.5) W = 12·S / (m²·(n³ − n)), S = Σ_j (Σ_i r_ij − m(n+1)/2)²."""
    validate_scores(scores)
    m: int = len(scores)
    n: int = len(scores[0])
    mean_sum: float = m * (n + 1) / 2
    s: float = sum((column_sum - mean_sum) ** 2 for column_sum in rank_sums(scores))
    return 12 * s / (m**2 * (n**3 - n))


def priority_indices(weights: list[float]) -> list[int]:
    """Место критерия: 1 — наибольший вес; равные веса делят одно место."""
    distinct: list[float] = sorted({round(w, 12) for w in weights}, reverse=True)
    return [distinct.index(round(w, 12)) + 1 for w in weights]


def evaluate_expertise(scores: list[list[float]]) -> dict[str, Any]:
    """Полный расчёт методики по матрице баллов."""
    sums: list[float] = rank_sums(scores)
    matrix: list[list[int]] = comparison_matrix(sums)
    weights: list[float] = specific_weights(matrix)
    w: float = kendall_w(scores)
    return {
        "experts": len(scores),
        "criteria": len(sums),
        "sums": sums,
        "matrix": matrix,
        "c": [sum(row) for row in matrix],
        "weights": weights,
        "priority": priority_indices(weights),
        "kendall_w": w,
        "consistent": w > W_THRESHOLD,
    }

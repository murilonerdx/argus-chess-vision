"""Montagem dos bots do laboratório a partir das escolhas da interface.

Chaves de nível: ``iniciante``/``convencional``/``forte``/``super`` (presets), ``custom`` (força
0–100), ``maia-1100``/``maia-1500``/``maia-1900`` (rede humana via lc0), ``skill`` (Skill Level
nativo do Stockfish, só adversário) e ``manual`` (você escolhe, só agente). A personalidade
Armadilheiro vira uma ``traps.TrapPolicy`` (armadilhas práticas só quando há motor conectado).

Personalidades ``espelho:<jogador>`` são aprendidas observando partidas (``chess.observation``): o
bot usa a força e os gostos ajustados do jogador e repete as aberturas dele. Com ``observed_only``
os bots não usam nada de repositórios: o livro de aberturas vira o das partidas observadas e o
modelo humano do Armadilheiro vira os seus lances observados.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import chess

from argus.chess.observation import MirrorPolicy, ObservedBook, ObservedModel, mirror_player
from argus.chess.openings import OpeningBook, book_if_ready
from argus.chess.personality import personality
from argus.chess.strength import (
    LEVELS,
    PRESET_VALUES,
    HumanReplies,
    MoveBook,
    MovePolicy,
    strength_from_value,
)

CUSTOM_KEY = "custom"
MANUAL_KEY = "manual"
SKILL_KEY = "skill"


def level_options(include_manual: bool = False, include_skill: bool = False) -> list[tuple[str, str]]:
    """(rótulo, chave) para os combos de nível; Maia só aparece se estiver instalado."""
    from argus.chess.maia import available_ratings

    opts = [(lv.label, key) for key, lv in LEVELS.items()]
    opts.append(("Força personalizada (0–100)", CUSTOM_KEY))
    opts += [(f"Maia {r} (humano)", f"maia-{r}") for r in available_ratings()]
    if include_skill:
        opts.append(("Stockfish (Skill Level)", SKILL_KEY))
    if include_manual:
        opts.append(("Você escolhe (lista de candidatos)", MANUAL_KEY))
    return opts


def level_value(key: str, custom_value: int) -> int:
    """Força 0–100 equivalente (para rating inicial e nivelamento)."""
    if key in PRESET_VALUES:
        return PRESET_VALUES[key]
    if key.startswith("maia-"):
        return max(0, min(100, round((int(key.split("-")[1]) - 600) / 14)))
    return custom_value


def bot_openings(observed_only: bool, observation: Any = None) -> Any:
    """Livro dos bots: o de aberturas (repositório) ou só o das partidas observadas."""
    if not observed_only:
        return book_if_ready()
    if observation is None:
        from argus.storage.observation_store import ObservationStore

        observation = ObservationStore()
    return ObservedBook(observation.replies_of(None), "partidas observadas")


def bot_name(key: str, custom_value: int, pers_key: str) -> str:
    if (player := mirror_player(pers_key)) is not None:
        return f"Espelho: {player}"
    if key.startswith("maia-"):
        return f"Maia {key.split('-')[1]}"
    pers = personality(pers_key).label
    if key in LEVELS:
        return f"{pers} · {LEVELS[key].label}"
    return f"{pers} {custom_value}"


def make_policy(
    key: str,
    custom_value: int = 50,
    pers_key: str = "equilibrado",
    natural: bool = True,
    book: MoveBook | None = None,
    openings: OpeningBook | None = None,
    rival: HumanReplies | None = None,
    clock: Callable[[chess.Color], float | None] | None = None,
    seed: int | None = None,
    observed_only: bool = False,
    observation: Any = None,
    mix: Any = None,
    experience: Any = None,
) -> Any:
    """MovePolicy (Stockfish), MirrorPolicy (espelho) ou MaiaPolicy. ``manual``/``skill`` não têm política.

    ``observation``: ``ObservationStore`` (criado sob demanda) para espelhos e ``observed_only``.
    ``mix``: ``move_mix.MoveMix`` — bots do Stockfish (sem Armadilheiro/espelho) passam a misturar
    lances muito bons, aprendidos (observados + ``experience``, ex.: ``LearningStore.move_stats``) e
    razoáveis.
    """
    if key in (MANUAL_KEY, SKILL_KEY):
        return None
    if (player := mirror_player(pers_key)) is not None:
        if observation is None:
            from argus.storage.observation_store import ObservationStore

            observation = ObservationStore()
        profile = observation.profile(player)
        if profile is None:
            raise ValueError(
                f"Ainda não há perfil de {player}: estude as partidas observadas na página Aprendizado."
            )
        return MirrorPolicy(
            profile,
            ObservedBook(observation.replies_of(player), player),
            seed=seed,
            natural=natural,
            clock=clock,
        )
    if key.startswith("maia-"):
        from argus.chess.maia import MaiaClient, MaiaPolicy

        return MaiaPolicy(MaiaClient(int(key.split("-")[1])), seed=seed)
    strength = LEVELS[key] if key in LEVELS else strength_from_value(custom_value)
    pers = personality(pers_key)
    if pers.trap_weight > 0:
        # Armadilheiro: o motor é conectado por quem o tem (adversário do laboratório); o modelo
        # humano supõe um adversário de força parecida com a do próprio bot.
        from argus.chess.traps import TrapPolicy, model_for_rating
        from argus.storage.progress import YOU, initial_bot_rating

        if observed_only:
            if observation is None:
                from argus.storage.observation_store import ObservationStore

                observation = ObservationStore()
            human: Any = ObservedModel(observation.replies_of(YOU), YOU)
        else:
            human = model_for_rating(initial_bot_rating(level_value(key, custom_value)))
        return TrapPolicy(
            strength,
            book,
            seed=seed,
            personality=pers,
            openings=openings,
            rival=rival,
            natural=natural,
            clock=clock,
            human_model=human,
        )
    if mix is not None:
        from argus.chess.move_mix import LearnedMoves, MixPolicy

        if observation is None:
            from argus.storage.observation_store import ObservationStore

            try:
                observation = ObservationStore()
            except Exception:
                observation = None
        # ``experience``: ``LearningStore`` (posição + estrutura de peões) ou só ``board -> V/E/D``
        learned = LearnedMoves(
            observation.replies_of(None) if observation is not None else None,
            getattr(experience, "move_stats", experience),
            getattr(experience, "struct_move_stats", None),
        )
        return MixPolicy(
            strength,
            mix,
            learned,
            seed=seed,
            personality=pers,
            book=book,
            openings=openings,
            rival=rival,
            natural=natural,
            clock=clock,
        )
    return MovePolicy(
        strength,
        book,
        seed=seed,
        personality=pers,
        openings=openings,
        rival=rival,
        natural=natural,
        clock=clock,
    )


def close_policy(policy: Any) -> None:
    client = getattr(policy, "client", None)
    if client is not None and hasattr(client, "close"):
        client.close()
    close = getattr(policy, "close", None)  # ex.: TrapPolicy fecha o modelo humano (lc0)
    if callable(close):
        close()


def mirror_options(observation: Any = None) -> list[tuple[str, str, str]]:
    """(rótulo, chave, dica) dos espelhos com perfil ajustado, para os combos de personalidade."""
    if observation is None:
        from argus.storage.observation_store import ObservationStore

        try:
            observation = ObservationStore()
        except Exception:
            return []
    out = []
    for summary in observation.players():
        prof = summary.profile
        if prof is None:
            continue
        pers = prof.personality()
        out.append((f"{pers.label} ({prof.level_text})", pers.key, pers.description))
    return out

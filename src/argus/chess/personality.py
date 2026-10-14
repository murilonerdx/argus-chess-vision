"""Personalidades dos bots do laboratório: o MESMO motor, preferências diferentes.

Uma personalidade só dá "descontos" (em centipeões) a certos tipos de lance entre os candidatos
que o nível de força já aceita — ela muda o estilo, nunca libera um lance fora do teto de perda.
Cada uma tem nome, cor do avatar, aberturas favoritas e frases para a narração. O Armadilheiro
usa a busca de chances práticas (``argus.chess.traps``) para preferir lances que armam armadilhas.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from argus.chess.move_tags import Tag


@dataclass(frozen=True)
class Personality:
    key: str
    label: str
    description: str
    color: str  # cor do avatar
    tag_bonus: dict[Tag, float] = field(default_factory=dict)  # cp de desconto por tipo de lance
    book_bonus: float = 15.0  # desconto para lances do livro de aberturas (variedade na abertura)
    gambit_bonus: float = 0.0  # desconto extra para lances de linhas chamadas "Gambit"
    safety_weight: float = 0.0  # cp por 100% de chance de derrota (modelo V/E/D) — penaliza risco
    chaos_weight: float = 0.0  # cp por 100% de chance de resultado decisivo — busca posições vivas
    trade_when_ahead: float = 0.0  # desconto para trocas quando já está ganhando (≥ +1,5)
    rival: bool = False  # usa o que sabe dos SEUS lances para preparar armadilhas
    # Peso do ganho prático esperado contra um modelo humano (``traps.TrapPolicy``): desconto =
    # peso × gain_cp. 0 = não procura armadilhas.
    trap_weight: float = 0.0
    phrases: tuple[str, ...] = ()

    @property
    def initial(self) -> str:
        return self.label[:1].upper()


PERSONALITIES: dict[str, Personality] = {
    p.key: p
    for p in (
        Personality(
            "equilibrado",
            "Equilibrado",
            "Sem manias: segue o nível de força, com um pouco de variedade nas aberturas.",
            "#2bd4c4",
            phrases=("Vamos ver…", "Lance sólido.", "Interessante."),
        ),
        Personality(
            "atacante",
            "Atacante",
            "Gosta de xeques, sacrifícios e de partir para cima do rei.",
            "#f0564f",
            tag_bonus={
                Tag.CHECK: 25,
                Tag.SACRIFICE: 45,
                Tag.KING_ATTACK: 35,
                Tag.FORK: 30,
                Tag.CAPTURE: 10,
                Tag.MATE: 100,
            },
            chaos_weight=20,
            phrases=("Ao ataque!", "Seu rei não está seguro.", "Sem medo!"),
        ),
        Personality(
            "muralha",
            "Muralha",
            "Prefere o lance mais seguro e troca peças quando está na frente.",
            "#58a6ff",
            tag_bonus={Tag.CASTLE: 25, Tag.QUIET: 10},
            safety_weight=120,
            trade_when_ahead=40,
            phrases=("Devagar e sempre.", "Nada de aventuras.", "Uma troca simplifica."),
        ),
        Personality(
            "gambiteiro",
            "Gambiteiro",
            "Abre com gambitos do livro e entrega material por iniciativa.",
            "#e6b450",
            tag_bonus={Tag.SACRIFICE: 30, Tag.DEVELOPMENT: 15},
            book_bonus=25,
            gambit_bonus=80,
            chaos_weight=15,
            phrases=("Um peão pela iniciativa!", "Gambito aceito?", "Desenvolvimento acima de tudo."),
        ),
        Personality(
            "caotico",
            "Caótico",
            "Procura posições complicadas, longe do empate.",
            "#bc8cff",
            tag_bonus={Tag.SACRIFICE: 20, Tag.PASSED_PAWN: 15},
            chaos_weight=90,
            phrases=("Que bagunça boa!", "Vamos complicar.", "Ninguém sai empatando daqui."),
        ),
        Personality(
            "posicional",
            "Posicional",
            "Lances tranquilos, desenvolvimento, estrutura de peões e roque.",
            "#3fb950",
            tag_bonus={
                Tag.QUIET: 20,
                Tag.DEVELOPMENT: 25,
                Tag.CASTLE: 30,
                Tag.PASSED_PAWN: 25,
                Tag.PAWN_PUSH: 10,
            },
            phrases=("Cada peça no seu lugar.", "Paciência.", "A estrutura decide."),
        ),
        Personality(
            "rival",
            "Rival",
            "Estuda os SEUS lances nas partidas e procura as posições onde você costuma errar.",
            "#ff7eb6",
            rival=True,
            phrases=("Eu conheço essa sua jogada…", "Já vi você errar aqui.", "Preparei algo para você."),
        ),
        Personality(
            "armadilheiro",
            "Armadilheiro",
            "Prefere lances que armam armadilhas práticas: a resposta natural de um humano perde.",
            "#f0883e",
            book_bonus=20,
            trap_weight=1.0,
            phrases=("Cuidado onde pisa…", "Esse peão parece de graça, não?", "Será que você vê?"),
        ),
    )
}
DEFAULT_PERSONALITY = "equilibrado"


def personality(key: str | None) -> Personality:
    return PERSONALITIES.get(key or DEFAULT_PERSONALITY, PERSONALITIES[DEFAULT_PERSONALITY])

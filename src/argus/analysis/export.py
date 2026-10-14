"""Exportação do relatório de análise em Markdown e HTML (arquivo único, sem recursos externos)."""

from __future__ import annotations

import datetime as _dt
import html
from pathlib import Path

import chess

from argus.analysis.batch import BatchReport, Moment
from argus.analysis.game_report import GameReport, Phase
from argus.analysis.training import TrainingPlan
from argus.chess.coach import MoveQuality

CHART_CLIP_CP = 500

QUALITY_COLORS = {
    MoveQuality.BEST: "#1f8a3a",
    MoveQuality.GOOD: "#5b6875",
    MoveQuality.INACCURACY: "#a87200",
    MoveQuality.MISTAKE: "#d9661f",
    MoveQuality.BLUNDER: "#d1352e",
    MoveQuality.UNKNOWN: "#8b97a5",
}


def _num(v: float | None, digits: int = 0, suffix: str = "") -> str:
    if v is None:
        return "—"
    return f"{v:.{digits}f}".replace(".", ",") + suffix


def _pawns(cp: int | None) -> str:
    return "—" if cp is None else _num(cp / 100, 1)


def _batch(report: BatchReport | GameReport) -> BatchReport:
    if isinstance(report, BatchReport):
        return report
    return BatchReport([report], report.player_name, report.player_color)


def _overview(batch: BatchReport) -> list[tuple[str, str]]:
    q = batch.quality_counts()
    moves = sum(q.values())
    return [
        ("Jogador", batch.player_label()),
        ("Partidas", str(len(batch.games))),
        ("Lances analisados", str(moves)),
        ("Precisão média", _num(batch.mean_accuracy, 1, "%")),
        ("Erros graves", str(q[MoveQuality.BLUNDER])),
        ("Erros", str(q[MoveQuality.MISTAKE])),
        ("Imprecisões", str(q[MoveQuality.INACCURACY])),
        ("Tendência", batch.trend_text().removeprefix("tendência: ")),
        ("Tempo por posição", _num(batch.time_s, 2, " s") + f" · MultiPV {batch.multipv}"),
    ]


def _phase_rows(batch: BatchReport) -> list[list[str]]:
    rows = []
    for phase in Phase:
        s = batch.phase_stats()[phase]
        rows.append([phase.value, str(s.moves), _num(s.mean_loss), _num(s.accuracy, 1, "%"), str(s.errors)])
    return rows


def _category_rows(batch: BatchReport) -> list[list[str]]:
    counts = batch.category_counts()
    losses = batch.category_mean_loss()
    total = sum(counts.values())
    return [
        [c.value, str(n), _num(100 * n / total, 0, "%"), _num(losses.get(c))]
        for c, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].value))
    ]


def _opening_rows(batch: BatchReport) -> list[list[str]]:
    return [
        [
            o.name,
            str(o.games),
            f"{_num(o.points, 1)}/{o.scored_games}" if o.scored_games else "—",
            _num(o.score_pct, 0, "%"),
            _num(o.accuracy, 1, "%"),
        ]
        for o in batch.opening_stats()
    ]


def _moment_rows(moments: list[Moment]) -> list[list[str]]:
    return [
        [
            m.game_label,
            m.move.move_text(),
            m.move.best_san or "—",
            _pawns(m.move.loss_cp),
            _num(m.move.win_drop, 0, " pp"),
            m.move.category.value if m.move.category else "—",
        ]
        for m in moments
    ]


def _game_facts(game: GameReport) -> str:
    parts = []
    if game.date:
        parts.append(game.date)
    if game.opening is not None:
        parts.append(f"{game.opening.name} ({game.opening.eco})")
    parts.append(f"precisão {_num(game.accuracy, 1, '%')}")
    if game.score is not None:
        parts.append(f"pontos {_num(game.score, 1)}")
    if not game.complete:
        parts.append(f"análise parcial ({len(game.moves)}/{game.plies} lances)")
    return " · ".join(parts)


# ================================================================ Markdown
def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _md_table(head: list[str], rows: list[list[str]]) -> list[str]:
    if not rows:
        return ["_(sem dados)_", ""]
    out = ["| " + " | ".join(_md_cell(h) for h in head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(_md_cell(c) for c in r) + " |" for r in rows]
    return [*out, ""]


def report_markdown(report: BatchReport | GameReport, plan: TrainingPlan | None = None) -> str:
    batch = _batch(report)
    now = _dt.datetime.now().strftime("%d/%m/%Y %H:%M")
    out = ["# Relatório de análise — ARGUS Chess Vision", "", f"Gerado em {now}.", ""]
    if batch.cancelled:
        out += ["> Análise interrompida: o relatório cobre só o que foi analisado.", ""]
    if batch.skipped:
        out += [f"> {batch.skipped} partida(s) sem o jogador (ou sem lances) foram puladas.", ""]
    out += ["## Resumo", ""]
    out += _md_table(["Indicador", "Valor"], [[k, v] for k, v in _overview(batch)])
    out += ["## Por fase", ""]
    out += _md_table(["Fase", "Lances", "Perda média (cp)", "Precisão", "Erros (≥ 0,8)"], _phase_rows(batch))
    out += ["## Por categoria de erro", ""]
    out += _md_table(["Categoria", "Erros", "%", "Perda média (cp)"], _category_rows(batch))
    out += ["## Por abertura", ""]
    out += _md_table(["Abertura", "Partidas", "Pontos", "Aproveitamento", "Precisão"], _opening_rows(batch))
    out += ["## Piores momentos", ""]
    out += _md_table(
        ["Partida", "Lance", "Melhor", "Perda (peões)", "Queda", "Categoria"],
        _moment_rows(batch.worst_moments()),
    )
    out += ["## Partidas", ""]
    for n, g in enumerate(batch.games, start=1):
        out += [f"### {n}. {g.label()}", "", _game_facts(g), ""]
        errs = g.errors()
        if errs:
            out += [
                f"- **{m.move_text()}** — {m.category.value if m.category else ''}, {m.quality.value}; "
                f"perda {_pawns(m.loss_cp)}; melhor era **{m.best_san or '—'}**"
                for m in errs
            ]
        else:
            out.append("- Nenhum erro de 0,8 peão ou mais.")
        out.append("")
    if plan is not None:
        out += ["## Plano de treino", ""]
        out += [f"- {r}" for r in plan.recommendations]
        out.append("")
        if plan.exercises:
            out += _md_table(
                ["Lance", "Partida", "Tema", "Perda (peões)", "Rating estimado", "FEN"],
                [
                    [e.move_text, e.game_label, e.theme, _pawns(e.loss_cp), _num(e.rating), f"`{e.fen}`"]
                    for e in plan.exercises
                ],
            )
    return "\n".join(out).rstrip() + "\n"


# ==================================================================== HTML
_CSS = """
:root { --bg:#f4f6f8; --card:#ffffff; --text:#1b232c; --muted:#5b6875; --border:#d4dae1; --accent:#0f9d90; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0f1216; --card:#161b22; --text:#e6edf3; --muted:#8b97a5; --border:#2a333e; --accent:#2bd4c4; }
}
body { background:var(--bg); color:var(--text); font-family:system-ui,"Segoe UI",sans-serif; margin:0;
  padding:24px 16px; line-height:1.45; }
main { max-width:980px; margin:0 auto; }
h1 { font-size:1.6rem; margin:0 0 4px; } h2 { margin-top:28px; font-size:1.2rem; }
.muted { color:var(--muted); }
.note { border-left:4px solid #a87200; padding:6px 10px; background:var(--card); }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:10px; }
.card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:10px 12px; }
.card b { display:block; font-size:1.35rem; }
table { border-collapse:collapse; width:100%; background:var(--card); font-size:.92rem; }
th, td { border:1px solid var(--border); padding:5px 8px; text-align:left; vertical-align:top; }
th { color:var(--muted); font-weight:600; }
.wrap { overflow-x:auto; }
section.game { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:10px 14px;
  margin:12px 0; }
svg { width:100%; height:auto; max-width:100%; }
code { font-size:.85em; word-break:break-all; }
"""


def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _html_table(head: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "<p class='muted'>(sem dados)</p>"
    th = "".join(f"<th>{_esc(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f"<div class='wrap'><table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>"


def eval_svg(game: GameReport, width: int = 640, height: int = 140) -> str:
    """Gráfico de avaliação (perspectiva do jogador) em SVG; erros marcados pela cor da qualidade."""
    pts = game.chart_points()
    pad = 6
    plies = max([p for p, _ in pts] + [1])

    def x(ply: int) -> float:
        return pad + (width - 2 * pad) * ply / plies

    def y(cp: int) -> float:
        v = max(-CHART_CLIP_CP, min(CHART_CLIP_CP, cp))
        return height / 2 - v / CHART_CLIP_CP * (height / 2 - pad)

    poly = " ".join(f"{x(p):.1f},{y(v):.1f}" for p, v in pts)
    side = game.player_color if game.player_color is not None else chess.WHITE
    dots = []
    for m in game.player_moves():
        if m.quality in (MoveQuality.MISTAKE, MoveQuality.BLUNDER) and m.eval_after is not None:
            value = m.eval_after if m.color == side else -m.eval_after
            dots.append(
                f"<circle cx='{x(m.ply):.1f}' cy='{y(value):.1f}' r='3.5' "
                f"fill='{QUALITY_COLORS[m.quality]}'><title>{_esc(m.move_text())}</title></circle>"
            )
    who = game.player_name or ("Brancas" if side == chess.WHITE else "Pretas")
    return (
        f"<svg viewBox='0 0 {width} {height}' role='img' aria-label='Avaliação por lance ({_esc(who)})'>"
        f"<rect width='{width}' height='{height}' fill='none' stroke='currentColor' stroke-opacity='.15'/>"
        f"<line x1='{pad}' x2='{width - pad}' y1='{height / 2}' y2='{height / 2}' stroke='currentColor' "
        f"stroke-opacity='.35'/>"
        f"<polyline points='{poly}' fill='none' stroke='#0f9d90' stroke-width='2'/>"
        + "".join(dots)
        + "</svg>"
    )


def report_html(report: BatchReport | GameReport, plan: TrainingPlan | None = None) -> str:
    batch = _batch(report)
    now = _dt.datetime.now().strftime("%d/%m/%Y %H:%M")
    parts = [
        "<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>Relatório de análise</title><style>{_CSS}</style></head><body><main>",
        "<h1>Relatório de análise — ARGUS Chess Vision</h1>",
        f"<p class='muted'>Gerado em {_esc(now)} · jogador: {_esc(batch.player_label())}</p>",
    ]
    if batch.cancelled:
        parts.append("<p class='note'>Análise interrompida: o relatório cobre só o que foi analisado.</p>")
    if batch.skipped:
        parts.append(
            f"<p class='note'>{batch.skipped} partida(s) sem o jogador (ou sem lances) foram puladas.</p>"
        )
    parts.append("<h2>Resumo</h2><div class='cards'>")
    parts += [
        f"<div class='card'><span class='muted'>{_esc(k)}</span><b>{_esc(v)}</b></div>"
        for k, v in _overview(batch)
    ]
    parts.append("</div>")
    parts.append("<h2>Por fase</h2>")
    parts.append(
        _html_table(["Fase", "Lances", "Perda média (cp)", "Precisão", "Erros (≥ 0,8)"], _phase_rows(batch))
    )
    parts.append("<h2>Por categoria de erro</h2>")
    parts.append(_html_table(["Categoria", "Erros", "%", "Perda média (cp)"], _category_rows(batch)))
    parts.append("<h2>Por abertura</h2>")
    parts.append(
        _html_table(["Abertura", "Partidas", "Pontos", "Aproveitamento", "Precisão"], _opening_rows(batch))
    )
    parts.append("<h2>Piores momentos</h2>")
    parts.append(
        _html_table(
            ["Partida", "Lance", "Melhor", "Perda (peões)", "Queda", "Categoria"],
            _moment_rows(batch.worst_moments()),
        )
    )
    parts.append("<h2>Partidas</h2>")
    for n, g in enumerate(batch.games, start=1):
        parts.append(f"<section class='game'><h3>{n}. {_esc(g.label())}</h3>")
        parts.append(f"<p class='muted'>{_esc(_game_facts(g))}</p>")
        parts.append(eval_svg(g))
        errs = g.errors()
        if errs:
            parts.append("<ul>")
            for m in errs:
                color = QUALITY_COLORS[m.quality]
                parts.append(
                    f"<li><b style='color:{color}'>{_esc(m.move_text())}</b> — "
                    f"{_esc(m.category.value if m.category else '')}, {_esc(m.quality.value)}; "
                    f"perda {_esc(_pawns(m.loss_cp))}; melhor era <b>{_esc(m.best_san or '—')}</b></li>"
                )
            parts.append("</ul>")
        else:
            parts.append("<p>Nenhum erro de 0,8 peão ou mais.</p>")
        parts.append("</section>")
    if plan is not None:
        parts.append("<h2>Plano de treino</h2><ul>")
        parts += [f"<li>{_esc(r)}</li>" for r in plan.recommendations]
        parts.append("</ul>")
        if plan.exercises:
            parts.append(
                _html_table(
                    ["Lance", "Partida", "Tema", "Perda (peões)", "Rating estimado", "FEN"],
                    [
                        [e.move_text, e.game_label, e.theme, _pawns(e.loss_cp), _num(e.rating), e.fen]
                        for e in plan.exercises
                    ],
                )
            )
    parts.append("</main></body></html>")
    return "\n".join(parts) + "\n"


def export_report(
    report: BatchReport | GameReport, path: str | Path, plan: TrainingPlan | None = None
) -> Path:
    """Grava o relatório; o formato vem da extensão (``.md``/``.markdown`` ou ``.html``/``.htm``)."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in (".md", ".markdown"):
        text = report_markdown(report, plan)
    elif suffix in (".html", ".htm"):
        text = report_html(report, plan)
    else:
        raise ValueError(f"Formato não suportado: {suffix or '(sem extensão)'} — use .md ou .html")
    path.write_text(text, encoding="utf-8")
    return path

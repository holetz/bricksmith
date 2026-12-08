"""Render a checked report as one self-contained HTML file: inline CSS and SVG, no script, no external asset."""

from __future__ import annotations

import html
import math
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.reports.barrier import DEFAULT_SENSITIVE_LEVELS, ReportRefused, check_report, unknown_block_finding
from bricksmith.reports.model import Chart, Table

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Iterable

    from bricksmith.registry.model import Registry
    from bricksmith.reports.barrier import Decision
    from bricksmith.reports.model import Report, Series

_CSS = (
    "body{font-family:sans-serif;margin:2rem;color:#212121}table{border-collapse:collapse;margin:1rem 0}"
    "th,td{border:1px solid #bdbdbd;padding:.3rem .6rem;text-align:left}th{background:#eeeeee}"
    "svg{max-width:100%}.legend span{margin-right:1rem}.note{color:#616161;font-size:.9rem}"
)
_PALETTE = ("#1565c0", "#ef6c00", "#2e7d32", "#6a1b9a", "#c62828", "#00838f")
_W, _H, _PAD = 480, 240, 36


def _e(value: object) -> str:
    return html.escape(str(value))


def _fmt(value: float) -> str:
    return f"{value:.4g}"


def _table(block: Table) -> str:
    head = "".join(f"<th>{_e(column.name)}</th>" for column in block.columns)
    width = len(block.columns)
    body = "".join("<tr>" + "".join(f"<td>{_e(cell)}</td>" for cell in row[:width]) + "</tr>" for row in block.rows)
    return f"<h2>{_e(block.title)}</h2><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _scale(series: Iterable[Series]) -> tuple[float, float]:
    values = [v for item in series for v in item.values if math.isfinite(v)]
    low, high = min([0.0, *values]), max([0.0, *values])
    return (low, high if high > low else low + 1.0)


def _chart(block: Chart) -> str:
    low, high = _scale(block.series)
    count = max(len(block.labels), 1)
    plot_w, plot_h = _W - 2 * _PAD, _H - 2 * _PAD

    def y(value: float) -> float:
        return _H - _PAD - (value - low) / (high - low) * plot_h

    slot = plot_w / count
    parts = [f'<svg viewBox="0 0 {_W} {_H}" role="img" aria-label="{_e(block.title)}">']
    parts.append(f'<line x1="{_PAD}" y1="{y(0):.1f}" x2="{_W - _PAD}" y2="{y(0):.1f}" stroke="#757575"/>')
    parts.append(f'<text x="2" y="{_PAD}" font-size="10">{_e(_fmt(high))}</text>')
    for i, label in enumerate(block.labels):
        parts.append(
            f'<text x="{_PAD + slot * (i + 0.5):.1f}" y="{_H - 12}" font-size="10" '
            f'text-anchor="middle">{_e(label)}</text>'
        )
    width = slot / (len(block.series) + 1)
    for s, item in enumerate(block.series):
        color = _PALETTE[s % len(_PALETTE)]
        points = [
            (_PAD + slot * (i + 0.5) + (s - (len(block.series) - 1) / 2) * (width if block.kind == "bar" else 0), v)
            for i, v in enumerate(item.values)
            if math.isfinite(v)
        ]
        if block.kind == "line" and points:
            path = " ".join(f"{x:.1f},{y(v):.1f}" for x, v in points)
            parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{path}"/>')
        for x, v in points:
            tip = f"<title>{_e(item.name)}: {_e(_fmt(v))}</title>"
            if block.kind == "bar":
                top, base = sorted((y(v), y(0)))
                parts.append(
                    f'<rect x="{x - width / 2:.1f}" y="{top:.1f}" width="{width:.1f}" '
                    f'height="{base - top:.1f}" fill="{color}">{tip}</rect>'
                )
            else:
                parts.append(f'<circle cx="{x:.1f}" cy="{y(v):.1f}" r="3" fill="{color}">{tip}</circle>')
    parts.append("</svg>")
    legend = "".join(
        f'<span><b style="color:{_PALETTE[s % len(_PALETTE)]}">&#9632;</b> {_e(item.name)}</span>'
        for s, item in enumerate(block.series)
    )
    return f'<h2>{_e(block.title)}</h2>{"".join(parts)}<div class="legend">{legend}</div>'


def _blocks_html(report: Report) -> str:
    """Draw every block; a block that is neither a table nor a chart is refused, never drawn."""
    parts: list[str] = []
    for block in report.blocks:
        if isinstance(block, Table):
            parts.append(_table(block))
        elif isinstance(block, Chart):
            parts.append(_chart(block))
        else:
            raise ReportRefused([unknown_block_finding(block)])
    return "".join(parts)


def render_report(
    report: Report,
    registry: Registry,
    decisions: Iterable[Decision] = (),
    *,
    sensitive_levels: tuple[str, ...] = DEFAULT_SENSITIVE_LEVELS,
    today: dt.date | None = None,
) -> str:
    """Return the report as one HTML string; raise :class:`ReportRefused` when the barrier refuses a source."""
    refused, released = check_report(report, registry, decisions, sensitive_levels=sensitive_levels, today=today)
    if refused:
        raise ReportRefused(refused)
    blocks = _blocks_html(report)
    checked = sum(len(sources) for block in report.blocks for sources in _block_sources(block))
    footer = f'<p class="note">{checked} sources checked against the registry.</p>'
    if released:
        rows = "".join(
            f"<tr><td>{_e(d.source)}</td><td>{_e(d.reason)}</td><td>{_e(d.author)}</td><td>{_e(d.expires)}</td></tr>"
            for d in released
        )
        footer += (
            "<h2>Recorded decisions</h2><table><thead><tr><th>Source</th><th>Reason</th><th>Author</th>"
            f"<th>Expires</th></tr></thead><tbody>{rows}</tbody></table>"
        )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{_e(report.title)}</title><style>{_CSS}</style></head>"
        f"<body><h1>{_e(report.title)}</h1>{blocks}{footer}</body></html>"
    )


def _block_sources(block: Table | Chart) -> list[tuple[str, ...]]:
    if isinstance(block, Table):
        return [c.sources for c in block.columns]
    return [block.label_sources, *(s.sources for s in block.series)]


def write_report(  # noqa: PLR0913 - mirrors render_report plus the target path
    path: Path | str,
    report: Report,
    registry: Registry,
    decisions: Iterable[Decision] = (),
    *,
    sensitive_levels: tuple[str, ...] = DEFAULT_SENSITIVE_LEVELS,
    today: dt.date | None = None,
) -> Path:
    """Write the report to ``path`` after the barrier passes; a refused report leaves no file."""
    text = render_report(report, registry, decisions, sensitive_levels=sensitive_levels, today=today)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target

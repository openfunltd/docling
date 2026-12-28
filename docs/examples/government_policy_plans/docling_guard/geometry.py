# ruff: noqa: RUF003
# Keep Traditional Chinese punctuation and frozen source excerpts intact.
"""Horizontal text-line geometry. No document names or expected phrases are used."""

import itertools
from dataclasses import dataclass
from statistics import median


@dataclass(frozen=True)
class Glyph:
    text: str
    left: float
    top: float
    right: float
    bottom: float
    source_index: int
    row_center: float | None = None
    font_height: float | None = None


@dataclass(frozen=True)
class Line:
    text: str
    left: float
    top: float
    right: float
    bottom: float
    glyph_indices: tuple[int, ...]
    source_backtrack: bool = False
    row_position: float | None = None

    @property
    def height(self):
        return self.bottom - self.top

    @property
    def order_key(self):
        return (
            self.row_position if self.row_position is not None else self.top,
            self.left,
        )


def lines_from_glyphs(glyphs: list[Glyph]) -> list[Line]:
    """Cluster glyphs by baseline; split large horizontal gaps before assigning regions.

    The caller must reject ambiguous column-spanning lines. This is deliberately
    not a page-wide reading-order algorithm.
    """
    if not glyphs:
        return []
    typical_height = median(
        g.font_height or g.bottom - g.top for g in glyphs if g.bottom > g.top
    )
    rows: list[list[Glyph]] = []
    centers: list[float] = []

    def center(g):
        return g.row_center if g.row_center is not None else (g.top + g.bottom) / 2

    for g in sorted(glyphs, key=lambda g: (center(g), g.left)):
        cy = center(g)
        choices = [
            i for i, y in enumerate(centers) if abs(y - cy) <= typical_height * 0.30
        ]
        if choices:
            i = min(choices, key=lambda i: abs(centers[i] - cy))
            rows[i].append(g)
            centers[i] = median(center(x) for x in rows[i])
        else:
            rows.append([g])
            centers.append(cy)
    result = []
    for row in rows:
        row_position = median(center(g) for g in row)
        # Ink boxes can overhang the preceding punctuation. Centers preserve
        # e.g. "增加，雖然" where 雖's left ink edge precedes the comma's.
        row.sort(key=lambda g: ((g.left + g.right) / 2, g.source_index))
        segments: list[list[Glyph]] = [[]]
        for g in row:
            if segments[-1] and g.left - segments[-1][-1].right > typical_height:
                segments.append([])
            segments[-1].append(g)
        for seg in segments:
            if not seg or not "".join(g.text for g in seg).strip():
                continue
            # Geometry determines line membership, never the character order
            # within a line. Preserve PDFium's source character sequence.
            seg.sort(key=lambda g: g.source_index)
            backtrack = any(
                (a.left + a.right) / 2 - (b.left + b.right) / 2 > typical_height * 0.5
                for a, b in itertools.pairwise(seg)
            )
            result.append(
                Line(
                    "".join(g.text for g in seg).strip(),
                    min(g.left for g in seg),
                    min(g.top for g in seg),
                    max(g.right for g in seg),
                    max(g.bottom for g in seg),
                    tuple(g.source_index for g in seg),
                    backtrack,
                    row_position,
                )
            )
    return sorted(result, key=lambda line_value: line_value.order_key)


def overlap(line: Line, bbox) -> float:
    area = max(0.0, line.right - line.left) * max(0.0, line.bottom - line.top)
    intersection = max(0.0, min(line.right, bbox.r) - max(line.left, bbox.l)) * max(
        0.0, min(line.bottom, bbox.b) - max(line.top, bbox.t)
    )
    return intersection / area if area else 0.0


def contiguous_runs(lines: list[Line], other_lines: list[Line]) -> list[list[Line]]:
    """Split a region if another region's line interrupts it in the same column."""
    if not lines:
        return []
    ordered = sorted(lines, key=lambda line_value: line_value.order_key)
    runs = [[ordered[0]]]
    for line in ordered[1:]:
        previous = runs[-1][-1]
        interrupted = any(
            previous.bottom <= other.top
            and other.bottom <= line.top
            and min(previous.right, line.right, other.right)
            > max(previous.left, line.left, other.left)
            for other in other_lines
        )
        if interrupted or line.top - previous.bottom > 2.0 * median(
            [previous.height, line.height]
        ):
            runs.append([])
        runs[-1].append(line)
    return runs


def text_with_source_spaces(indices, characters):
    """Keep zero-area PDF spaces that have no usable glyph geometry."""
    pieces = []
    previous = None
    for i in indices:
        if previous is not None and i > previous + 1:
            between = "".join(characters.get(j, "") for j in range(previous + 1, i))
            if (
                between
                and between.isspace()
                and "\n" not in between
                and "\r" not in between
            ):
                pieces.append(between)
        pieces.append(characters[i])
        previous = i
    return "".join(pieces).strip()

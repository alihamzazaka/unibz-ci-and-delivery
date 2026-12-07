"""Regenerates documentation/domain-concept-map.png (python documentation/draw_concept_map.py)."""
import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

SEARCH = "Availability Search\n(for a date range)"
PERIOD = "Loan Period\n(from – to dates)"
STATUS = "Loan Status\n(active / cancelled)"
nodes = {  # name: (x, y)
    SEARCH:         (0.6, 4.2),
    "Equipment":    (5.0, 4.2),
    "User":         (0.6, 2.2),
    "Loan":         (5.0, 2.2),
    PERIOD:         (9.2, 2.2),
    "Overlap Rule": (0.6, 0.2),
    STATUS:         (5.0, 0.2),
}
edges = [  # (src, dst, label)
    ("User", "Equipment", "adds / updates /\nremoves / views"),
    ("User", "Loan", "creates / changes / cancels"),
    ("User", SEARCH, "runs"),
    (SEARCH, "Equipment", "finds free"),
    ("Loan", "Equipment", "is for"),
    ("Loan", PERIOD, "covers"),
    ("Loan", STATUS, "has"),
    ("Overlap Rule", "Loan", "forbids two active loans of the\nsame equipment with overlapping periods"),
]
W, H = 2.2, 0.8
fig, ax = plt.subplots(figsize=(13, 7))
ax.set_xlim(-0.6, 10.4); ax.set_ylim(-0.6, 4.8); ax.axis("off")
ax.set_title("Domain concept map – Project 2: Equipment Lending", fontsize=16, pad=12)
for n, (x, y) in nodes.items():
    ax.add_patch(FancyBboxPatch((x - W / 2, y - H / 2), W, H, boxstyle="round,pad=0.02,rounding_size=0.15",
                                fc="#eaf2fb" if n in ("Equipment", "Loan") else "white", ec="black", lw=1.4))
    ax.text(x, y, n, ha="center", va="center", fontsize=12)


def border(p, q):
    (x, y), (qx, qy) = p, q
    dx, dy = qx - x, qy - y
    t = min((W / 2 + .05) / abs(dx) if dx else 9, (H / 2 + .05) / abs(dy) if dy else 9)
    return x + dx * t, y + dy * t


for s, d, label in edges:
    p, q = nodes[s], nodes[d]
    a, b = border(p, q), border(q, p)
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=16, lw=1.3))
    horizontal = abs(a[1] - b[1]) < 1e-6  # put labels of horizontal arrows above the line
    ax.text((a[0] + b[0]) / 2, (a[1] + b[1]) / 2 + (0.08 if horizontal else 0), label,
            va="bottom" if horizontal else "center", ha="center", fontsize=10,
            style="italic", bbox=dict(fc="white", ec="none", pad=1.5))
ax.text(-0.55, -0.55, "Concepts are nouns (boxes); arrow labels describe their relationships.",
        fontsize=9, color="#555")
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "domain-concept-map.png")
fig.savefig(out, dpi=150, bbox_inches="tight")
print(out)

"""Regenerates documentation/domain-concept-map.png (python documentation/draw_concept_map.py)."""
import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

MANAGER, PERIOD, STATUS = "Inventory\nManager", "Loan Period", "Loan Status"
nodes = {  # name: (x, y)
    MANAGER:        (0.8, 4.0),
    "Inventory":    (5.0, 4.0),
    "Equipment":    (9.2, 4.0),
    "Borrower":     (0.8, 2.0),
    "Loan":         (5.0, 2.0),
    STATUS:         (9.2, 2.0),
    "Availability": (0.8, 0.0),
    PERIOD:         (5.0, 0.0),
}
CORE = ("Equipment", "Loan")
edges = [  # (src, dst, label, multiplicity at src, multiplicity at dst)
    (MANAGER, "Inventory", "maintains", "", ""),
    ("Inventory", "Equipment", "contains", "1", "0..*"),
    ("Borrower", "Loan", "takes out", "1", "0..*"),
    ("Loan", "Equipment", "reserves", "0..*", "1"),
    ("Loan", STATUS, "has", "", "1"),
    ("Loan", PERIOD, "spans", "1", "1"),
    ("Borrower", "Availability", "searches", "", ""),
    ("Availability", PERIOD, "is derived from", "", "0..*"),
]
W, H = 2.2, 0.8
fig, ax = plt.subplots(figsize=(13, 7))
ax.set_xlim(-0.6, 10.6); ax.set_ylim(-1.0, 4.7); ax.axis("off")
ax.set_title("Domain concept map – Equipment Lending", fontsize=16, pad=12)
for n, (x, y) in nodes.items():
    ax.add_patch(FancyBboxPatch((x - W / 2, y - H / 2), W, H, boxstyle="round,pad=0.02,rounding_size=0.15",
                                fc="#dbe9f9" if n in CORE else "white", ec="black", lw=2 if n in CORE else 1.3))
    ax.text(x, y, n, ha="center", va="center", fontsize=12, weight="bold" if n in CORE else "normal")


def border(p, q):
    (x, y), (qx, qy) = p, q
    dx, dy = qx - x, qy - y
    t = min((W / 2 + .05) / abs(dx) if dx else 9, (H / 2 + .05) / abs(dy) if dy else 9)
    return x + dx * t, y + dy * t


for s, d, label, m_src, m_dst in edges:
    a, b = border(nodes[s], nodes[d]), border(nodes[d], nodes[s])
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=16, lw=1.3, color="black"))
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = (dx * dx + dy * dy) ** 0.5
    nx, ny = -dy / length, dx / length          # unit normal, used to keep text off the line
    if ny < 0 or (ny == 0 and nx > 0):
        nx, ny = -nx, -ny                       # always the upper / left side
    ax.text((a[0] + b[0]) / 2 + nx * 0.17, (a[1] + b[1]) / 2 + ny * 0.17, label,
            ha="center" if abs(dy) < 1e-6 else "right", va="center", fontsize=10.5, style="italic")
    for text, (px, py), t in ((m_src, a, 0.22 if abs(dx * dy) < 1e-6 else 0.5), (m_dst, b, -0.38)):
        if text:                                # multiplicities sit on the other side of the line
            ax.text(px + dx / length * t - nx * 0.17, py + dy / length * t - ny * 0.17, text,
                    ha="center", va="center", fontsize=9, color="#1f4e8c")

# business rule attached to the concept it constrains
rx, ry = 9.2, 0.0
ax.add_patch(FancyBboxPatch((rx - 1.25, ry - 0.5), 2.5, 1.0, boxstyle="round,pad=0.02,rounding_size=0.1",
                            fc="#fff8e1", ec="#a67c00", lw=1.2, ls="--"))
ax.text(rx, ry, "Rule: loan periods of the\nsame equipment must\nnot overlap", ha="center", va="center", fontsize=9.5)
ax.plot([5.0 + W / 2 + 0.05, rx - 1.3], [0, 0], ls="--", lw=1.1, color="#a67c00")

ax.text(-0.55, -0.9, "Boxes are domain concepts (nouns); arrows are relationships; blue numbers say how many "
        "(0..* = any number); blue boxes are the core concepts.", fontsize=9, color="#555")
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "domain-concept-map.png")
fig.savefig(out, dpi=150, bbox_inches="tight")
print(out)

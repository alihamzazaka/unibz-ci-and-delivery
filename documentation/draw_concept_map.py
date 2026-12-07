"""Regenerates documentation/domain-concept-map.png (python documentation/draw_concept_map.py)."""
import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

# Same style as the bicycle-repair example in the course slides:
# concepts are nouns, the labels on the arrows describe their relationships.
nodes = {  # name: (x, y)
    "Borrower":  (1.0, 2.2),
    "Loan":      (5.0, 2.2),
    "Equipment": (9.0, 2.2),
    "Lender":    (1.0, 0.0),
    "Inventory": (5.0, 0.0),
}
edges = [  # (src, dst, label)
    ("Borrower", "Loan", "takes out"),
    ("Loan", "Equipment", "is for"),
    ("Lender", "Inventory", "maintains"),
    ("Inventory", "Equipment", "contains"),
    ("Borrower", "Inventory", "searches"),
]
W, H = 2.2, 0.8
fig, ax = plt.subplots(figsize=(12, 4.6))
ax.set_xlim(-0.4, 10.4); ax.set_ylim(-0.9, 3.0); ax.axis("off")
ax.set_title("Domain concept map – Equipment Lending", fontsize=16, pad=10)
for n, (x, y) in nodes.items():
    ax.add_patch(FancyBboxPatch((x - W / 2, y - H / 2), W, H, boxstyle="round,pad=0.02,rounding_size=0.15",
                                fc="white", ec="black", lw=1.4))
    ax.text(x, y, n, ha="center", va="center", fontsize=13)


def border(p, q):
    (x, y), (qx, qy) = p, q
    dx, dy = qx - x, qy - y
    t = min((W / 2 + .05) / abs(dx) if dx else 9, (H / 2 + .05) / abs(dy) if dy else 9)
    return x + dx * t, y + dy * t


for s, d, label in edges:
    a, b = border(nodes[s], nodes[d]), border(nodes[d], nodes[s])
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=16, lw=1.3, color="black"))
    ax.text((a[0] + b[0]) / 2, (a[1] + b[1]) / 2 + 0.1, label, ha="center", va="bottom", fontsize=11,
            style="italic", bbox=dict(fc="white", ec="none", pad=1))
ax.text(-0.35, -0.8, "Concepts are nouns; the labels on the arrows describe their relationships.",
        fontsize=9, color="#555")
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "domain-concept-map.png")
fig.savefig(out, dpi=150, bbox_inches="tight")
print(out)

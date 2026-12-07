"""Regenerates documentation/domain-concept-map.png (python documentation/draw_concept_map.py)."""
import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

FOCUS = "Focus question: who lends which equipment to whom, and what keeps one item from being lent twice?"
# Hierarchy (Novak): people at the top, what they work with in the middle, the thing it is all about at the bottom.
nodes = {  # name: (x, y)
    "Borrower":  (3.2, 4.0),
    "Lender":    (8.8, 4.0),
    "Loan":      (3.2, 2.0),
    "Inventory": (8.8, 2.0),
    "Equipment": (6.0, 0.0),
}
edges = [  # (src, dst, label, is_cross_link, label position along the arrow 0..1)
    ("Borrower", "Loan", "takes out", False, 0.5),
    ("Lender", "Inventory", "maintains", False, 0.5),
    ("Loan", "Equipment", "reserves", False, 0.5),
    ("Inventory", "Equipment", "lists", False, 0.5),
    ("Borrower", "Inventory", "searches", True, 0.5),
]
W, H = 2.2, 0.8
fig, ax = plt.subplots(figsize=(11, 7))
ax.set_xlim(-0.2, 10.4); ax.set_ylim(-1.0, 5.2); ax.axis("off")
ax.set_title("Domain concept map – Equipment Lending", fontsize=16, pad=6)
ax.text(5.1, 4.95, FOCUS, ha="center", va="center", fontsize=10.5, style="italic", color="#333")
for n, (x, y) in nodes.items():
    ax.add_patch(FancyBboxPatch((x - W / 2, y - H / 2), W, H, boxstyle="round,pad=0.02,rounding_size=0.15",
                                fc="white", ec="black", lw=1.4))
    ax.text(x, y, n, ha="center", va="center", fontsize=13)


def border(p, q):
    (x, y), (qx, qy) = p, q
    dx, dy = qx - x, qy - y
    t = min((W / 2 + .05) / abs(dx) if dx else 9, (H / 2 + .05) / abs(dy) if dy else 9)
    return x + dx * t, y + dy * t


for s, d, label, cross, pos in edges:
    a, b = border(nodes[s], nodes[d]), border(nodes[d], nodes[s])
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=16, lw=1.3, color="black",
                                 ls="--" if cross else "-"))
    ax.text(a[0] + (b[0] - a[0]) * pos, a[1] + (b[1] - a[1]) * pos, label, ha="center", va="center",
            fontsize=11, style="italic", bbox=dict(fc="white", ec="none", pad=2))

# the business rule as a proposition: "Loan must not overlap (another) Loan"
lx, ly = nodes["Loan"]
ax.add_patch(FancyArrowPatch((lx - W / 2 - 0.05, ly + 0.22), (lx - W / 2 - 0.05, ly - 0.22),
                             connectionstyle="arc3,rad=2.2", arrowstyle="-|>", mutation_scale=16,
                             lw=1.3, color="black"))
ax.text(lx - W / 2 - 1.15, ly, "must not\noverlap another,\nfor the same\nequipment", ha="right", va="center",
        fontsize=10.5, style="italic")

ax.text(-0.15, -0.9, "Concepts are nouns; the labels on the arrows describe their relationships. "
        "The dashed arrow is a cross-link between the two branches.", fontsize=9, color="#555")
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "domain-concept-map.png")
fig.savefig(out, dpi=150, bbox_inches="tight")
print(out)

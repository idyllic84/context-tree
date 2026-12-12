"""CTM-Fold: one main conversation whose record is primary; the work tree, assignments, pinned rules and folds are an index
over it; judgments are separate calls; sub conversations (pi sessions) do the work and their returns are folded back.
Design: docs/fold-design.md. The mainline CTM (`context_tree.ctm2`) is unchanged."""

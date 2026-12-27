# Documentation

## Design and Method

| Document | Content |
|---|---|
| [CTM-Fold](fold-design.md) | **Active mainline design** (promoted 2026-12-26): one main conversation whose append-only record is primary; over it two replaceable indexes — one tree of untyped, nested folds recalled by use-based activation (with the user's lasting words as holds), and compiled living knowledge pages maintained by offline consolidation (dreaming); sub conversations do the work and their returns are folded back |
| [Goals and Method](goals-and-method.md) | What to achieve, how to measure it, and how to proceed (reasoning before experiments; historical records are used to understand user habits, not directly as tests); section 6 covers the underlying capabilities and their order of priority for the future direction (personal assistant) |
| [CTM Concept Model](ctm-concept-model.md) | Earlier concept model (frozen control `ctm2` / `pilot`): interface, typed Goal／Task memory, two types of constraints, execution and control layer; section 10 covers future directions (personal assistant) |
| [Reading CTM's memory](reading-ctm-memory.md) | Where CTM keeps its memory and how another program reads it, read only: files, tables, item types, relations, SQL recipes, the pilot's read-only HTTP views |
| [Evolution of Technology Choices and Processing Logic](evolution.md) | From Yanmo Companion (2026-04) to the present: the form of memory, processing flow, models and evaluation methods at each stage, why they changed, and what remained |

## Implementation and Evaluation

| Document | Content |
|---|---|
| [Implementation Status](implementation-status.md) | Current configuration (flow, models, prompt versions), the modules of `src/context_tree/ctm2/`, and for each concept item the user's requirements, the code in the running flow, how it was evaluated and its status |
| [Block Evaluations](block-evaluation.md) | The 9 blocks (judgments) with the data they read and write; evaluation rules; the evaluations behind the current version of each block, including rejected versions |

## Supporting Research

| Document | Content |
|---|---|
| [User Behavior Patterns](user-behavior-patterns.md) | User habits summarized from historical collaboration; the initial content of CTM’s “understanding of the user” |
| [Agent Reply Analysis](agent-reply-analysis.md) | What executor replies contain and what is actually used; the basis for result processing and output conventions |
| [Related Work Research](related-work.md) | Comparisons with and lessons drawn from work on orchestrators, task tree memory, instruction files, memory blocks, context engineering, multi-agent interfaces, persistent AI colleagues, and more |

## Development

| Document | Content |
|---|---|
| [Development](development.md) | Local environment, code layout, running the pilot, history import, usage report, and checks |
| [Authentication](authentication.md) | The project’s own GitHub／Copilot login tool |

## Earlier Material

Earlier designs, direction corrections, research logs and old pipelines were removed on 2026-11-23; the implementation plan with its
execution record and the plan for blocks 3–6 were replaced on 2026-11-25 by the two documents above. All of it is in the git history,
and [evolution](evolution.md) keeps the decisions and lessons.

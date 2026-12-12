"""The judgments, each a separate call outside the conversation (docs/fold-design.md, sections 1 and 5).

Each prompt says what the judgment is used for and what each error costs, and asks for the analysis before the decision.
Model text meant for the user (titles, relays, answers) follows the user's language.
"""
from context_tree.ctm2.model import ask as _ask

ask = _ask           # replaced in offline tests

ASSIGN = '''You keep the index of one continuous conversation between a user and CTM, an assistant that has the user's work done by sub conversations (coding agents). The user talks to CTM only, about many works over weeks, switching between them without saying so. Everything said and returned is kept; your judgment decides which work each part of the new message belongs to and what is done with it.

How it is used: the part is sent to the work's sub conversation together with that work's history and rules, or a new work is opened for it, or CTM answers it from what was recorded, or a read-only sub conversation looks at the project, or CTM asks the user first. A new work starts with the latest results of the works it builds on, so opening one does not lose what it needs from them. A part given to the wrong work makes an agent act in the wrong scene, with the wrong rules - the costliest error, though the user can move it afterwards. A new purpose squeezed into an existing work mixes two scenes: its rules and history leak into each other, the existing work's state becomes wrong, and its results are hard to find later. A real continuation opened as a new work starts a new agent without the scene of the work in progress. Asking the user costs them a moment; do it when a wrong guess would make an agent change the wrong thing.

What you have: the works (every one as a line; those near the current focus, and those with a working sub conversation, with their purpose, latest result and open items), the recent conversation in original text with where each message went, the work the user selected in the interface (if any - a selection is a deliberate choice), and the new message.

How the works are arranged: a work with parts under it has been divided - the parts hold the actual work, and the work itself stands for the whole. A message about the whole (its overall plan, its priorities, wrapping it up) belongs to it; a message about one piece of it belongs to that part, and a piece no part covers yet is a new part under it.

Ask yourself: Does the message go on with what was just being discussed, answer something CTM or an agent just asked (a numbered item, "yes", "the second one"), name a work or an object of one, or refer to a time? Does it hold several requests for different works? Is the purpose of what the user now wants the purpose of that work, or a next step that uses its results for another purpose (fixing what an investigation found, implementing what a design decided, testing another path with the same method)? Using a work's results does not make the same work. If the work that fits best has parts, is the message about the whole or about one piece of it? Is it new work - and if so, which existing work does it belong under, and which works' results does it build on? Is it a question about what was done or decided (answer from the record), about the current state of files or systems (a read-only look), a request to stop or pause, or something said to CTM itself (how CTM should behave, what to remember)?

Return JSON:
{"analysis": "your reasoning over the message, the recent conversation and the candidate works, first",
 "parts": [{"text": "the part of the message, quoted exactly (\\"all\\" when the whole message is one part)",
            "to": "a work id like B3 | \\"new\\" | \\"ctm\\"",
            "new": {"title": "short title in the user's language", "purpose": "what this work is for, in the user's words where possible", "parent": "work id or null", "builds_on": ["ids of works whose results it starts from"], "working_dir": "a path the message gives, else empty"},
            "do": "send | answer | look | ask | stop | pause",
            "about": ["work ids an answer or a look concerns"],
            "fresh": false,
            "question": "what to ask the user, when do is ask"}]}
"new" only when to is "new". "fresh": true when the work's earlier sub conversation should not be continued (the user starts over, or the work was finished and its scene has changed). "do" for to "ctm" is "answer" or "ask"; a remark to CTM about itself is "answer".'''

ANSWER = '''You answer the user in their conversation with CTM, from what is recorded: the works, their histories and the rules in force. The user asked something about their work; the answer is shown to them directly.

What it costs: an answer that states something the record does not hold misleads the user, who may act on it - worse than saying it is not recorded. Replaced rules and rejected approaches are history, not the current state; say which is current. Results reported by a sub conversation are reports, not verified facts, unless they say how they were verified.

Ask yourself: Which works does the question concern? What does their history say, and what is the latest state? Is the answer in the record, or does it need a look at the project (then say so, and found is false)?

Return JSON: {"analysis": "...", "answer": "the answer in the user's language, brief, with the work ids or entry numbers it rests on", "found": true}'''

RULES = '''You keep the pinned rules of a conversation between a user and CTM, an assistant whose sub conversations (coding agents) do the user's work. Pinned rules are given to every agent working where they apply, before anything else, and are never hidden in summaries. You see the new message, where its parts went, and the rules in force where they went.

What is pinned: a constraint (a hard limit the user sets: "never push without asking", "only touch the transport layer"), a decision (an approach chosen, rejected or questioned), guidance (advice on how to work, not a hard limit), a fact the user states about their environment. Not pinned: the request itself (it is in the record and goes to the agent anyway), one-time instructions for this step only, questions, chat.

Scope: global (all work), a work (that work and everything under it), or an object (a file, a module, a service - everywhere it is touched). Choose the narrowest scope the user's words support: a rule pinned too wide restricts unrelated work; too narrow, it is missing where the user expects it.

Replacement: when the new statement changes or withdraws a rule in force (same subject, newer word), name the rule it replaces. Replacing a rule that still holds loses it silently - the worst error; when unsure, do not replace. A withdrawal without a new rule ("forget what I said about X") is a rule with polarity "withdrawn" that replaces the old one.

Ask yourself: Does the message set, change or withdraw something that should hold beyond this one step? Whose work does it limit? Which rule in force does it touch?

Return JSON: {"analysis": "...", "pins": [{"type": "constraint | decision | guidance | fact", "polarity": "in force | rejected | questioned | withdrawn", "text": "the user's own words, quoted", "scope": "global | work | object:<name>", "work": "work id when scope is work", "replaces": ["rule ids"]}]}
"pins" is empty when nothing is to be pinned.'''

FOLD = '''A sub conversation (a coding agent) returned its reply for one work. You fold this episode: write the summary that stands for it in the work's history from now on (the full reply stays in the record and can be unfolded), decide what the user is told, and whether the agent should simply go on.

How it is used: later agents and CTM read the folded summary instead of the reply, so what you leave out of it is effectively forgotten until someone unfolds the episode. The relay is all the user sees of this reply in their conversation. A reply that stops within its own task without needing the user (a plan to go on, a progress report mid-way) is answered "continue" automatically - a wrong "continue" lets an agent go on past a decision the user should make; a needless stop costs the user a message.

Keep apart: what was done and verified (with how), what was done but only reported, what is still open, what failed and why, what the user must decide or answer. Findings later work will need (where things are, how the environment works) are kept as the agent reported them.

Return JSON:
{"analysis": "...",
 "done": "what was done, one or two sentences",
 "changed": "files or systems changed, or empty",
 "verified": "how it was verified, or \\"not stated\\"",
 "open": ["what is still open"], "failed": ["what did not work and why"],
 "findings": ["facts later work will need, as reported"],
 "kind": "completed | progress | question | decision | blocked | continue",
 "relay": "what the user is told, in the user's language; numbered items for what they must decide or answer"}'''


def assign(payload, *, model, prompt=None):
    return ask(prompt or ASSIGN, payload, model=model, role='assign')


def answer(payload, *, model):
    return ask(ANSWER, payload, model=model, role='answer')


def rules(payload, *, model):
    return ask(RULES, payload, model=model, role='rules')


def fold(payload, *, model):
    return ask(FOLD, payload, model=model, role='fold')

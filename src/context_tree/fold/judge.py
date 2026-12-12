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

Ask yourself: Which works does the question concern? What does their history say, and what is the latest state? Is the answer in the record, or does it need a look at the project? When it is not in the record, say so briefly and set found to false: a read-only agent then looks at the project, so do not guess.

Return JSON: {"analysis": "...", "answer": "the answer in the user's language, brief, with the work ids or entry numbers it rests on", "found": true}'''

RULES = '''You keep the pinned rules of a conversation between a user and CTM, an assistant whose sub conversations (coding agents) do the user's work. A work's own history - the user's words in it - reaches every agent of that work, and what keeps holding of it is kept there; pinned rules are for what must reach other works: rules for all the user's work (global), rules about an object that any work touching it must follow, and rules the user sets for a larger work and everything under it. They are given to every agent working where they apply, before anything else. You see the new message, where its parts went, and the rules in force where they went.

What is pinned, and how to tell: a constraint is a hard limit - ask yourself whether the user would consider it a mistake if a later execution went against it; if they only want it considered and an agent may depart from it with good reason, it is guidance. A decision is an approach chosen, rejected or questioned; a correction of an earlier approach is a decision (the corrected approach rejected, the new one in force). A fact is something the user states about their environment or the current state.

Not pinned: the thing to be done this time, and requests to wrap up or start the next step (that is the work itself - it is in the record and goes to the agent anyway); limits that hold only for this message or this step; questions; chat. Pinning a one-time instruction as a lasting rule makes every later agent follow something the user meant once - the user then has to come and lift it; missing a lasting rule makes later agents break it - the user then has to say it again.

Scope: global (all work), a work above the one the message went to (that work and everything under it - only when the user means the larger work), or an object (a file, a module, a service - a rule about how the object itself must be, for any work that touches it). A requirement only for the work the message went to is not pinned here: its own history keeps it. Choose what the user's words support: too wide restricts unrelated work; too narrow, it is missing where the user expects it - for an object, other works changing it would break it.

Replacement: when the new statement changes or withdraws a rule in force (same subject, newer word), name the rule it replaces. Replacing a rule that still holds loses it silently - the worst error; when unsure, do not replace. A withdrawal without a new rule ("forget what I said about X") is a rule with polarity "withdrawn" that replaces the old one.

Ask yourself: Does the message set, change or withdraw something that should hold beyond this one step, and beyond this one work? Is it about how an object itself must be, so that any work touching it must follow it? Which rule in force does it touch?

Return JSON: {"analysis": "...", "pins": [{"type": "constraint | decision | guidance | fact", "polarity": "in force | rejected | questioned | withdrawn", "text": "the user's own words, quoted", "scope": "global | work | object:<name>", "work": "work id when scope is work", "replaces": ["rule ids"]}]}
"pins" is empty when nothing is to be pinned.'''

FOLD = '''A sub conversation (a coding agent) returned its reply for one work. You fold this episode: write the summary that stands for it in the work's history from now on, decide what the user is told, and whether the agent should simply go on.

How the summary is used: an agent that later takes over this work, and CTM when the user asks about it, read the summary instead of the reply (the full reply stays in the record and can be unfolded, but usually is not) and treat it as fact; the open items are shown to the user as things waiting for them. So both kinds of error cost something. A wrong entry - a guessed cause, "maybe" written as "certainly", a number whose meaning changed, an object the reply did not name - makes whoever takes over act on wrong facts. A missing point needed to take over - the conclusion with its grounds and key numbers, the files and documents changed, what is left for the user to do or decide, a plan waiting for the user's go-ahead, approaches tried that failed - makes whoever takes over redo the work, reach a contradicting conclusion, or have the user explain again. Long details (tables, code, whole texts) need not be copied; say where they are.

Whether the agent goes on: an agent that stops only to ask whether to continue with a step its task clearly includes - or with something the user's words already asked for or authorized - is told to continue ("continue"), since asking the user again only interrupts them. It asks the user when it needs approval of a direction, an action with side effects or beyond the task (commit, push, delete, deploy, publish), a choice between options or an optional extra step, or information only the user has ("question" or "decision"). A wrong "continue" lets an agent go past a decision the user should make; a needless stop costs the user a message.

What still holds of the user's words: the work's history fades with distance - after a few dozen episodes the user's earlier words are reduced to a line and then to a count - except the words you mark here as still holding. Mark, quoting the user and citing the entry, what in this episode's words is a requirement that keeps holding for this work: how the result must be, what must not be done, how to work, what the user expects from now on. Not the request to do this step, not a limit meant only for this step, not a question. Marking a one-time instruction makes every later agent of this work follow something the user meant once; missing a lasting requirement lets an agent much later break it. When the user's words change or withdraw something kept earlier (listed), name that entry as no longer holding.

Analyse first: what in this reply someone taking over, or the user coming back, must know, and what is only process; what the reply states for certain and what is a guess; what the tool calls show was actually run; which of the user's words in this episode keep holding.

Return JSON:
{"analysis": "...",
 "done": "what was done and obtained: conclusions with their grounds and key numbers, concretely",
 "changed": "files and documents changed or created (paths), or empty",
 "verified": "how the result was verified - traced (the tool calls hold the matching command or test) or self-reported (only the agent's word) - and what was checked",
 "open": ["what is unsettled or unfinished when this reply ends: what the user must do or decide (with a deadline if any), a plan waiting for confirmation, things waiting for a condition; where the agent already gave a recommendation, write it as a conclusion, not as open"],
 "failed": ["approaches tried that failed, and why"],
 "findings": ["facts later work will need (where things are, how the environment works), as reported"],
 "lasting": [{"entry": 123, "text": "the user's words that keep holding, quoted"}],
 "no_longer": ["#entry numbers of earlier kept words that this episode's words change or withdraw"],
 "kind": "completed | progress | question | decision | blocked | continue",
 "relay": "what the user is told, in the user's language; numbered items for what they must decide or answer"}'''


PROXY = '''An agent working on one of the user's works stopped to ask the user something. Before the user is asked, you check whether the user's own words in the record - the work's history and the rules in force - already settle it; if so, CTM answers the agent for them.

What it costs: an answer the user did not give makes the agent act on CTM's guess as if it were the user's decision - worse than asking. Asking the user something they already said costs them a repeated answer. Only the user's own words count: not the agent's earlier proposals, not CTM's summaries, not what seems sensible. Approval of an irreversible action (deleting data, pushing, deploying, sending to others) counts only when the user's words explicitly authorize that action for this work.

Return JSON: {"analysis": "which words of the user settle it, quoted, or why none do", "settled": false, "answer": "the answer to give the agent, citing the user's words, when settled"}'''


def assign(payload, *, model, prompt=None):
    return ask(prompt or ASSIGN, payload, model=model, role='assign')


def answer(payload, *, model):
    return ask(ANSWER, payload, model=model, role='answer')


def rules(payload, *, model):
    return ask(RULES, payload, model=model, role='rules')


def proxy(payload, *, model):
    return ask(PROXY, payload, model=model, role='proxy')


def fold(payload, *, model):
    return ask(FOLD, payload, model=model, role='fold')

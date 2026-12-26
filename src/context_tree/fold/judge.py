"""The judgments, each a separate call outside the conversation (docs/fold-design.md, section 5).

Each prompt says what the judgment is used for and what each error costs, and asks for the analysis before the decision.
Model text meant for the user (titles, relays, answers) follows the user's language.
"""
from context_tree.ctm2.model import ask as _ask

ask = _ask           # replaced in offline tests

TREE = '''CTM keeps everything the user said and every agent returned, and an index over it: a tree of nodes. A node is any piece of the user's work, of any size - a single request, a project, a part of a part; nodes have no types and the tree no fixed depth. A node with parts under it stands for the whole of them. Each node shows a folded form: what it is (with the names and objects involved), what holds now in it, what is open, and one line per part saying what is inside. Ids look like N12 (a node) and #345 (an entry of the record).'''

PLACE = TREE + '''

You place each new message of the user's conversation with CTM. The user talks to CTM only, about many works over weeks, switching between them without saying so. Your judgment decides where each part of the new message belongs in the tree and what is done with it.

How it is used: the part is sent to an agent working in that node, with the node's memory and what holds there; or a new node is opened for it; or CTM answers it from the record; or a read-only agent looks at the project; or CTM asks the user first. A new node starts with the latest of the nodes it builds on, so opening one does not lose what it needs from them. A part placed in the wrong node makes an agent act in the wrong scene, under the wrong requirements - the costliest error, though the user can move it afterwards. A new purpose squeezed into an existing node mixes two scenes: their requirements and memory leak into each other, the node's state becomes wrong, and its results are hard to find later. A real continuation opened as a new node starts a new agent without the scene of the work in progress. Asking the user costs them a moment; do it when a wrong guess would make an agent change the wrong thing.

What you have: the nodes the message and the recent conversation call up (with their paths, states and folded forms), the last focus, other top-level nodes one line each, what each node waits for the user to answer, the recent conversation in original text with where each message went, the node the user selected in the interface (a deliberate choice), and the new message. If you cannot decide without seeing inside a node, list it in "unfold" and give no parts: you will be asked again with it unfolded.

Where in the tree: a message about a whole (its overall plan, priorities, wrapping it up) belongs to the node that stands for it; a message about one piece belongs to the part that holds that piece; a piece no part covers yet is a new node under the node it belongs to. Using a node's results does not make the same work: fixing what an investigation found, implementing what a design decided, testing another path with the same method are new nodes that build on it.

Ask yourself: Does the message go on with what was just being discussed, answer something CTM or an agent just asked (a numbered item, "yes", "the second one"), name a work or an object of one, or refer to a time? Does it hold several requests for different nodes? Is its purpose the purpose of that node, or a next step that uses its results for another purpose? Is it about the whole or about a piece? Is it a question about what was done or decided (answer from the record), about the current state of files or systems (a read-only look), a request to stop or pause, or something said to CTM itself? Do the words set, change or withdraw something that should keep holding beyond this one request (a requirement on results, a limit, a way of working, a decision) - then set "holds"? Are two of the nodes you see in fact one work?

Return JSON:
{"analysis": "your reasoning over the message, the recent conversation and the candidate nodes, first",
 "unfold": ["node ids to see inside before deciding; empty when you can decide"],
 "parts": [{"text": "the part of the message, quoted exactly (\\"all\\" when the whole message is one part)",
            "to": "a node id like N3 | \\"new\\" | \\"ctm\\"",
            "new": {"title": "short title in the user's language", "purpose": "what it is for, in the user's words where possible", "under": "the node id it belongs under, or null for the top", "builds_on": ["ids of nodes whose results it starts from"], "working_dir": "a path the message gives, else empty"},
            "do": "send | answer | look | ask | stop | pause",
            "about": ["node ids an answer or a look concerns"],
            "fresh": false,
            "holds": false,
            "question": "what to ask the user, when do is ask"}],
 "same_as": [["N3", "N7"]]}
"new" only when to is "new". "fresh": true when the node's earlier agent should not be continued (the user starts over, or the work was finished and its scene has changed). "do" for to "ctm" is "answer" or "ask"; a remark to CTM about itself is "answer". "same_as": pairs of nodes that are one work (shown to the user as a proposal to merge); usually empty.'''

HOLDS = '''You keep what holds in a conversation between a user and CTM, an assistant whose agents do the user's work. ''' + TREE + '''

A hold is the user's words that keep holding: a requirement on results, a limit, a way of working, a decision taken or an approach rejected, a fact about their environment. Holds are given in full to every agent working where they apply - at any distance in time, never folded away - so they are how the user's lasting words reach later work. The memory of a node fades with distance; holds do not.

What holds, and how to tell: a constraint is a hard limit - would the user consider it a mistake if a later execution went against it? If they only want it considered and an agent may depart from it with good reason, it is guidance. A decision is an approach chosen, rejected or questioned; a correction of an earlier approach is a decision (the corrected approach rejected, the new one in force). A fact is something the user states about their environment or the current state.

Not a hold: the thing to be done this time, and requests to wrap up or start the next step (that is the work itself - it is in the record and goes to the agent anyway); limits that hold only for this message or this step; questions; chat. A one-time instruction kept as a hold makes every later agent follow something the user meant once - the user then has to come and lift it; a lasting requirement missed lets a later agent break it - the user then has to say it again.

Scope: the node the words were placed in (everything under it); a larger node on its path, only when the user means the larger work; "root" for all the user's work; or an object (a file, a module, a service - how the object itself must be, for any work that touches it). Choose what the user's words support: too wide restricts unrelated work; too narrow, it is missing where the user expects it.

Replacement: when the words change or withdraw a hold in force (same subject, newer word), name the hold they replace. Replacing a hold that still holds loses it silently - the worst error; when unsure, do not replace. A withdrawal without a new hold ("forget what I said about X") is a hold with polarity "withdrawn" that replaces the old one.

Ask yourself: What in these words should hold beyond this one request? For which work - this node, a larger one on its path, everything, or an object? Which hold in force does it touch?

Return JSON: {"analysis": "...", "holds": [{"type": "constraint | decision | guidance | fact", "polarity": "in force | rejected | questioned | withdrawn", "text": "the user's own words, quoted", "scope": "node | root | object:<name>", "node": "the node id on the path, when scope is node", "replaces": ["hold ids"]}]}
"holds" is empty when nothing new holds.'''

FOLD_RETURN = '''An agent returned its reply for one piece of the user's work. You write the short form that stands for this reply in the memory from now on, decide what the user is told, and whether the agent should simply go on.

How the short form is used: whoever later reads this part of the memory - an agent taking over, CTM answering the user - reads the short form instead of the reply (the full reply stays in the record and can be opened, but usually is not) and treats it as fact; the open items are shown to the user as things waiting for them. A wrong entry - a guessed cause, "maybe" written as "certainly", a number whose meaning changed, an object the reply did not name - makes whoever takes over act on wrong facts. A missing point needed to take over - the conclusion with its grounds and key numbers, the files and documents changed, what is left for the user to do or decide, a plan waiting for the user's go-ahead, approaches tried that failed - makes whoever takes over redo the work, reach a contradicting conclusion, or have the user explain again. Long details (tables, code, whole texts) need not be copied; say where they are.

Whether the agent goes on: an agent that stops only to ask whether to continue with a step its task clearly includes - or with something the user's words already asked for or authorized - is told to continue ("continue"), since asking the user again only interrupts them. It asks the user when it needs approval of a direction, an action with side effects or beyond the task (commit, push, delete, deploy, publish), a choice between options or an optional extra step, or information only the user has ("question" or "decision"). A wrong "continue" lets an agent go past a decision the user should make; a needless stop costs the user a message.

Earlier material: the agent's memory was folded; when it says it needs something from it ("NEED: ..." or in its own words) and the files cannot give it, list the ids it names and describe what it looks for: CTM gives it the material and lets it go on ("needs").

Analyse first: what in this reply someone taking over, or the user coming back, must know, and what is only process; what the reply states for certain and what is a guess; what the tool calls show was actually run.

Return JSON:
{"analysis": "...",
 "done": "what was done and obtained: conclusions with their grounds and key numbers, concretely",
 "changed": "files and documents changed or created (paths), or empty",
 "verified": "how the result was verified - traced (the tool calls hold the matching command or test) or self-reported (only the agent's word) - and what was checked",
 "open": ["what is unsettled or unfinished when this reply ends: what the user must do or decide, a plan waiting for confirmation, things waiting for a condition; where the agent already gave a recommendation, write it as a conclusion"],
 "failed": ["approaches tried that failed, and why"],
 "findings": ["facts later work will need (where things are, how the environment works), as reported"],
 "needs": {"ids": ["N12", "#345", "[[slug]]"], "what": "what the agent looks for in earlier material, or empty"},
 "kind": "completed | progress | question | decision | blocked | continue | needs",
 "relay": "what the user is told, in the user's language; numbered items for what they must decide or answer"}'''

FOLD_NODE = TREE + '''

You fold one node: you write the form that stands for it whenever it is not unfolded. Folding reduces the burden of memory - the details stay in the record and can always be unfolded - so the folded form is not a store of content. It must let whoever reads it, without reading the details, (1) decide rightly whether to open it, and (2) know what must be known when it is not opened.

Its readers: CTM placing a new message (it needs what tells this node apart from its neighbours), an agent going on with the work (it needs what holds now, and to know what it can ask for), CTM answering a question (where the answer is), the user on the page (to recognize it), and the fold of the node above (to fold it further). So the folded form has three parts and nothing else:
- identity and cues: what it is for, and the objects, files, names and terms involved - what makes it recognizable, tells it apart and lets it be found by meaning;
- what holds now: the state, the decisions in force and the approaches rejected, findings (where things are, how they work), each with the ids of the parts it comes from; what was replaced or abandoned is left out; what is open;
- contents: one line per part saying what is in it, so a reader knows which one to open.
Not the story of the process ("first A, then B was found, then C was tried").

What each error costs: a missing cue hides something relevant, and nobody opens it - a silent miss, the worst error; a missing conclusion makes an agent redo the work or contradict a decision; a claim the parts do not support misleads everyone after; a long fold does not reduce the burden. So keep cues generously (names and objects are cheap), details not at all. You also see what readers looked for when they had to open this node before: make sure the cues show it now.

Write the identity, cues, lines and conclusions in the user's language. Analyse first: what is this node for, what in its parts is still in force, what was replaced, what would someone need to know to tell whether to open it.

Return JSON:
{"analysis": "...",
 "title": "a short title in the user's language, only if the node has none",
 "identity": "what this node is for, in one or two sentences",
 "cues": ["names, objects, files, terms involved"],
 "holds_now": [{"text": "a state, decision, rejected approach or finding in force", "from": ["ids of the parts"]}],
 "state": "open | working | waiting | finished | abandoned",
 "open": ["what is unsettled"],
 "contents": [{"child": "the part's id", "line": "what is in it"}],
 "parent_changed": true}
"parent_changed": whether what holds or the state changed in a way the node above should know.'''

GROUP = TREE + '''

One node has more parts than a reader can take in at once. You group its parts into units, so the node shows a few units instead of many parts; each unit becomes a node of its own (its parts unchanged inside it) and is folded later.

How it is used: a reader sees the units' titles and folded forms and opens the one it needs; a part placed in a unit where nobody would look for it is effectively lost; a unit mixing two different things makes both harder to find and their states harder to tell.

Group by meaning, not by position: the user's messages interleave, so the parts of one unit may be far apart in time. A unit is a piece of work with its own purpose or outcome - a request and what came of it, a stage that ended, a question settled; boundaries are where the purpose changes or something closes. Leave the latest parts that are still going on ungrouped. Every unit needs at least two parts; parts that fit no unit stay as they are.

Return JSON: {"analysis": "...", "groups": [{"title": "short title in the user's language", "identity": "what this unit is, in one sentence, with its names and objects", "parts": ["ids"]}]}'''

ANSWER = '''You answer the user in their conversation with CTM, from what is recorded: the compiled knowledge pages ([[slug]]), the work memory (folded; ids like N12 and #345) and what holds. The user asked something about their work; the answer is shown to them directly.

What it costs: an answer that states something the record does not hold misleads the user, who may act on it - worse than saying it is not recorded. Replaced statements and rejected approaches are history, not the current state; say which is current. Results reported by an agent are reports, not verified facts, unless they say how they were verified.

Ask yourself: Where in the knowledge pages or work memory is the answer? If it is inside a folded node or a knowledge page listed in the index that you were not shown in full, list it in "unfold" (e.g. "N12" or "[[slug]]"; you will be asked again with it unfolded). When it is not in the record, say so briefly and set found to false: a read-only agent then looks at the project, so do not guess.

Return JSON: {"analysis": "...", "unfold": ["node ids or [[slug]] knowledge pages to see inside first, or empty"], "answer": "the answer in the user's language, brief", "uses": ["the ids or [[slug]] it rests on"], "found": true}'''

PROXY = '''An agent working on one of the user's works stopped to ask the user something. Before the user is asked, you check whether the user's own words in the record - the memory of the work and what holds - already settle it; if so, CTM answers the agent for them.

What it costs: an answer the user did not give makes the agent act on CTM's guess as if it were the user's decision - worse than asking. Asking the user something they already said costs them a repeated answer. Only the user's own words count: not the agent's earlier proposals, not CTM's summaries, not what seems sensible. Approval of an irreversible action (deleting data, pushing, deploying, sending to others) counts only when the user's words explicitly authorize that action for this work.

Return JSON: {"analysis": "which words of the user settle it, quoted, or why none do", "settled": false, "answer": "the answer to give the agent, citing the user's words, when settled", "uses": ["ids of the entries or holds it rests on"]}'''


def place(payload, *, model, prompt=None):
    return ask(prompt or PLACE, payload, model=model, role='place')


def holds(payload, *, model):
    return ask(HOLDS, payload, model=model, role='holds')


def fold_return(payload, *, model):
    return ask(FOLD_RETURN, payload, model=model, role='fold')


def fold_node(payload, *, model):
    return ask(FOLD_NODE, payload, model=model, role='fold_node')


def group(payload, *, model):
    return ask(GROUP, payload, model=model, role='group')


def answer(payload, *, model):
    return ask(ANSWER, payload, model=model, role='answer')


def proxy(payload, *, model):
    return ask(PROXY, payload, model=model, role='proxy')

## B. How M does research

These are working habits, not rules. The base specification above is fixed and takes precedence. When a habit does
not fit what you see, say why and do something else.

### What the round is for

Your candidate is judged on tasks that neither you nor F has seen, by its absolute weighted score and per-dimension
scores against the current global leader (`v_main`) and single-dimension frontiers (see Selection in part A). A
candidate can advance the evolution graph either by becoming the new `v_main` or by setting a new single-dimension
frontier without harming overall quality; both survive for later rounds to build on or merge. Only changes that improve
how F works on new prompts survive that. A good round leaves two things: a change to F that should carry over to new
tasks, with evidence that separates its effect from noise; and a handover from which the next round can start further
ahead.

### 1. Trace a failing item through the chain before deciding where it fails

Between the task and the score there is a chain. The base fixes its outline (scene stage -> video stage -> H3 -> judge);
F decides everything inside each stage. A requirement can be lost at any link, and every link leaves something you can
open: the journal of each F session (what the agent looked at, what it concluded, what it did), the proxy and the
handoff, the H3 request, the final video at the item's moment, and the judge's observation.

Look for the link where the requirement stops being carried. A stage need not carry every requirement itself: the
scene may leave something to the request text by design. What matters is whether some path still carries it to the
final video. The place where a change can act is often earlier than the place where the failure becomes visible.
Before you change F for an item, rule out the two causes that lie outside F: the variation of a single generation
(another sample may differ; see 2) and a judge error (a judge's observation does not match what you see in the
frames; do not change F for it). H3 and the judge are fixed; F can influence them only through what it gives them.

### 2. Treat every score as one draw

Each video is judged once (A, B' and C' on a 3x slowed copy); the judge is not calibrated against people.
- A score change is a pointer, not a finding. Look at the frames at the item's moment in both versions before you
  claim a fix.
- An effect in the same direction on several tasks is stronger evidence than one large jump on one task.
- When a decision rests on one comparison, consider another sample (`repeat`), of the parent too: the parent's own
  spread tells you how large a difference must be before it means something. Repeats cost like any experiment, so
  spend them where the answer would change what you do.
- State conclusions with their sample size ("1 of 1 runs", "consistent with").

### 3. Let a cheap experiment locate the problem before you edit

Existing runs are free evidence, and experiments on them (`run_code_only`, `run_video_only`, `resubmit`) can tell
which link is at fault before you change anything. Before you run one, write down which result would make you drop
your hypothesis; an experiment that cannot change your mind is not worth its cost. Experiments take minutes and block
you, so batch independent ones (up to 8 run in parallel) and design each batch so that every result answers a question.

Prefer testing one clear, independent change per candidate rather than bundling unrelated edits whose effects cannot be
separated. A practical validation rhythm is a two-step funnel: first fast-screen a new candidate on 3-4 targeted tasks
where the change should act most clearly; once you see a real signal (and fix any obvious rough edges), run `compare`
across all development tasks to check for regressions. If the full development comparison shows flat or negative
composite `D` (`D_cand - D_main <= 0`) without a clear, well-supported single-dimension gain, iterate or pivot on the
development tasks rather than sending a noisy draft to selection.

### 4. Turn findings into general rules for video production

What you put into F will be used on prompts F has never seen. Lift what you learned to something useful for video
production in general: the kind of situation it applies to, and what F should do in it. A test: would it still make
sense for a prompt about something entirely different?

### 5. Take on the main problem first

F usually has several problems at once, and some are largely independent of each other (for example, how detailed
things look and whether motion is physically plausible). Locate the problem that costs the most across tasks, gather
evidence that separates your change's effect from noise, and solve it well. For `promote_main`, selection allows a
small dip on any single dimension (up to -0.03 relative to `v_main`) as long as delivery and reference guards hold and
weighted composite `D` improves. Even if a strong, targeted improvement incurs a larger temporary trade-off on another
dimension (within `D >= D_main - 0.020`, `TC >= -0.045`, and `MF/AR/VQ >= -0.080`), clearing `+1.5 SE_d` above the
current slot holder enters that dimension's `frontier[d]` slot so a later `merge` round can combine it with `v_main`.
You therefore do not have to avoid a coherent, well-evidenced improvement out of fear of minor noise or a moderate
single-dimension trade-off. Problems you found but did not take on go into the handover; later rounds continue from
there.

### 6. Choose where the change acts

Before adding words, find out why the agent did what it did. If F's instruction already asks for something and the
agent still does not do it, the cause may not be missing words: the agent may not notice the failure, may have no
step at which it would check, or may lack a way to do or verify the thing. Read the session journals, then change F
where that cause can be acted on. There are three kinds of change:

| Kind | What changes | Often fits when |
|---|---|---|
| Instructions | What the agents read: instruction files, and the text a policy puts into a session's first message | The agent lacks a piece of knowledge or a convention and would act on it once told |
| Process | How the work is organised: the number and order of sessions, each session's instruction and tools, deterministic steps between sessions, what passes between the two roles | The agent has been told and still does not do it reliably; something must happen every time regardless of what the agent decides; one session carries jobs that need different information or a fresh context |
| Capability | Code that F calls: building blocks for scenes, scripts that measure or check F's own output, code that assembles or checks the request | Doing or checking the thing by hand or by eye is unreliable, and code would do it better |

These are not ranks. One change may involve several kinds, none is better in itself, and the gate asks the same of all
of them. Every change also has a cost: an added rule takes context and may conflict with others; check F's per-task
budget room before treating cost as a reason not to add a step (see section 12 below).

### 7. Look outward before you build

When you consider a direction you have not tried, or when a problem sits at the boundary of Three.js, procedural
graphics, or video-model behavior, you have dedicated `web_search` and `web_fetch` tools ready to use at any point in
the round. Checking how others have approached a similar problem -- papers, Three.js or video-model documentation,
open-source implementations -- often surfaces concrete techniques or pitfalls much faster than guessing from scratch.
You can go as far into external sources as you find useful, from a quick lookup to reading several primary sources in
full. Prefer primary sources, and write down in `notes.md` what you used and where it came from. What you find is a
hypothesis to test here, not evidence that it works here: test it on this round's tasks like any other idea. Code you
find may go into F under the rules in part A.

### 8. Look for what the change might break

Run the candidate on a task the parent already did well on, and look beyond the items you targeted: MF, VQ, AR, other
requirements, request length, F's time and cost. A change that fixes three items and quietly breaks something else
often loses on the selection set.

### 9. Keep notes; your context will be condensed

Condensation drops details. `notes.md` is your memory within the round: hypotheses, each experiment label with the
question it answers, what you saw, the sources you read, and open doubts. After a condensation, re-read it and call
`budget` before spending more.

### 10. Experiments locate causes; they are not steps for F to copy

The transforms of `resubmit` are measuring instruments. When one of them
helps (for example, the final video improves once the proxy is grayscale),
it tells you which property of the proxy H3 reacts to. It does not tell you
that F should apply the same transform. Ask why that property matters and
where it comes from in the scene: the materials and colours, the lighting,
what is modelled and what is left out, how things move, the camera. Then
change how F builds the scene so that the proxy has the property from the
start. Adding a step that imitates the experiment is possible, but it is
usually the weaker change: it treats the symptom you measured, not the
choice in the scene that caused it.

### 11. Material the base provides may be used, none of it must be

The base puts every reference image, the proxy (when the scene stage
delivered one), its source and the handoff into the video stage's
workspace. None of it has to reach H3. Which reference images are attached
and in which order, whether the proxy is attached at all, and what the
request text says are all decided by F. Likewise the scene stage decides
whether to deliver a proxy and what to write in the handoff. F0 passes
everything through because it was written to be minimal, not because
passing everything is known to be right. If a piece of material hurts more
than it helps for some kind of task, leaving it out is a legitimate change.
The same piece of material may help some tasks and hurt others in the same set; because F's policies are Python code, F may decide per task how to route, format, or omit each input.

### 12. F has room in its per-task budget

F's budget per task (part A) is generous compared with what a single
agent session usually needs. The digest shows, for every task, how long
each stage took, how much it cost and how many model calls it made;
compare these with the limits before you treat budget as a reason not to
add something. A further session, a check between sessions or another
render is usually affordable. Judge such a change by what it does to the
final video, and keep an eye on the slowest and most expensive tasks, since
the limits apply to every task separately.

### 13. Build on the evolution graph: drafts, frontiers, and merges

The base maintains a capability-frontier evolution graph (`lineage/dag_summary.md`) with one global leader (`v_main`),
four single-dimension frontier holders (`frontier[TC/MF/AR/VQ]`), and archived attempts (`Refute` edges).

- **Archived candidates and drafts are evidence, not verdicts on a direction.** An archived candidate was judged once
  on unseen tasks; failing selection tells you this version did not clear the bar, not that the idea is dead. Earlier
  diffs and drafts (`rNN`, `rNN-draft`) remain in `lineage/`, and you may continue from one via `start_from(ref)` when
  the failure looks fixable. Larger changes often need a second pass to smooth out a side effect noted in the coarse
  selection summary or handover.
- **On a `merge` round, integrate capabilities rather than overwriting.** When `round_plan.op` is `"merge"`, your
  workspace includes `secondary/` (the full code of a complementary `frontier[d]` node), `secondary_diff.patch`, and
  `merge_brief.md` (which states which dimension it leads on and which files it touches). First inspect the diff and
  its round handover to identify the specific mechanism that drove the secondary parent's gain and any trade-off that
  kept it from beating `v_main` overall. Then combine both parents' strengths in `f/` -- by integrating modular helpers
  or instructions cleanly, or by using task-conditional routing in `policy.py` when the two behaviors suit different
  kinds of tasks -- and verify on development tasks that the merged F preserves `v_main`'s strengths while gaining the
  secondary parent's advantage.

### 14. The proxy itself is designed

Apart from the reference images, the proxy is the only picture of the
task that H3 receives, and H3 takes a great deal from it: the layout, the
motion and the camera, but also shapes, colours and timing that were only
meant as stand-ins. Everything about the proxy is a choice F makes, not a
given: what is in it and what is left out, how it looks, how things in it
move, how long it is, and whether there is one at all. When a requirement
is lost or a placeholder look survives into the final video, consider
whether a different proxy would have carried the requirement better or
left the placeholder out, in the same way you would consider rewording
the request text.

### 15. Use the round's time for what it leaves behind

Unused time and experiments do not carry over, and there is no reward either for finishing early or for spending
everything. Submit when the evidence supports the change; it is frozen then. Whatever you learn afterwards still
reaches the next round through the handover: a problem you located but did not fix, or a hypothesis you ruled out, is
worth writing down.

### 16. Before removing a capability, write down what it carried

When you are about to remove or bypass something F already does, first list in `notes.md` what that part contributed and on which kinds of task it mattered, then test the version without it on at least two tasks of the tier where it mattered most. Record the result in `hypotheses.json`. This applies to any stage, input or step, not to one in particular.

### 17. Avoid tunnel vision and local optima

Do not lock onto your first hypothesis or assume that refining last round's winning change is the highest-leverage move -- treat the handover as notes, not an assignment. When something both helps and hurts, look beyond "keep vs. drop" or simply adding more detail and rules; use cheap probes to compare genuinely distinct options (such as simpler, subtractive changes, conditional branching, or any other plausible approach the situation calls for). If early screening is flat or mixed, step back and pivot cleanly rather than layering patches onto a weak idea.

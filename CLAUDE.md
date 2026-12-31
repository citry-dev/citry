# CLAUDE.md - Citry

Operating rules for AI agents working on this repository. Architectural
facts live in [`docs/agent/INDEX.md`](docs/agent/INDEX.md);
the reasoning behind these rules is in
[`docs/agent/RATIONALE.md`](docs/agent/RATIONALE.md).

When working inside a specific crate or package, also read its `AGENTS.md`
for local pointers and gotchas (e.g.
[`crates/citry_template_parser/AGENTS.md`](crates/citry_template_parser/AGENTS.md)).

## Working mode - always use the fable-mode skill

When NOT using Fable model, always work in the `fable-mode` skill
([`.claude/skills/fable-mode/SKILL.md`](.claude/skills/fable-mode/SKILL.md)) for
any non-trivial task here: map the stages before editing, delegate independent
reads and analysis to parallel sub-agents, verify each stage against its
expected output before advancing, and run reviewer before delivery. This sits
on top of the mechanisms below, not instead of them: a structural change still
goes through the prior-art header (Mechanism 1) and the `ExitPlanMode` plan
(Mechanism 2).

Keep the user informed when the actual cost is much higher than expected. If
an unexpected problem adds more than 30 minutes, or the task takes more than
twice the initial estimate, report what is consuming the time, which work is
mandatory, which work is optional, and the fastest safe path forward before
continuing.

## Delegating to subagents and workflows

These rules apply whenever you spawn a subagent (the Agent tool) or run a
Workflow. A delegated agent never sees your conversation, only the brief you
write. General-purpose and saved agents load this file when they start, but
Explore and Plan agents do not, and by default no agent loads the crate
`AGENTS.md` files or the design docs for its area on its own. So the brief
carries the rules, or the work is done without them.

- **Every brief names the files the agent must read.** For every agent, name
  the relevant crate's `AGENTS.md` and any linked design doc for the area it
  touches. Tell Explore, Plan, and Workflow agents to read `CLAUDE.md` first;
  the others already have it, so point them at the sections that matter for
  the task rather than asking them to read the whole file again. That is how
  the prior-art gate, the cross-binding audit (Mechanism 4), the code
  conventions, and the house style travel with the work. Do not assume the
  agent will find the files.
- **Coding subagents also work in the `fable-mode` skill.** Any agent that
  writes or edits code runs the same map, delegate, verify loop you do (see
  Working mode above), so say so in the brief. A read-only research or
  enumeration agent does not need it.
- **Effort for delegated work.** Give a delegated task at least **high or greater**
  reasoning effort; for coding, and for detailed analysis (line-by-line review,
  per-file audits). Delegated work gets the same effort you would give it
  yourself, not less. In a Workflow, set `effort` on the `agent()` calls; for a
  subagent, run the session at that effort (or pick an agent/model tier that
  matches). When the delegated work is simply lookup, enumeration, or another
  simple task, lower the effort to match.
- **Routine work runs on the latest Sonnet model.** Hand these tasks to an
  agent on the newest Sonnet model (`model: "sonnet"` on the Agent tool or a
  Workflow `agent()` call) instead of the main reasoning model: writing or
  updating tests, linting, formatting, renames, small fixes, and running
  checks (`scripts/check.py`, CI reruns) and fixing what they report. Prose
  passes and cold reads of docs also run on Sonnet; the saved
  `docs-cold-reader` agent already does. The main reasoning model keeps the
  work that needs judgement: design, debugging an unknown cause, technical
  and security review, and anything in a high-risk area below. A routine task
  that turns out to need a design decision or an unclear root cause goes back
  to the main model rather than being guessed at.
- **One agent per pull request or issue.** Give each pull request, issue, or
  other self-contained code change its own fresh agent, using the saved
  [`implementer`](.claude/agents/implementer.md) agent, with `model: "sonnet"`
  when the change is routine work as described above. Do not send one agent
  through several pull requests in a row. Every turn re-reads the agent's
  whole conversation, so a long-lived agent pays again for its earlier pull
  requests on every later turn. Pass what the next agent needs (what is done,
  what is next, open decisions) in a short progress file named in its brief.
  The measurements behind this rule are in
  [`docs/agent/RATIONALE.md`](docs/agent/RATIONALE.md#token-cost-of-long-running-agents).
- **Long-running agents report progress.** Ask every long-running agent for
  a short progress note at each stage boundary and at least every 20
  minutes, and relay each note to the maintainer in a few lines. When you
  start one, say what it will do and roughly how long it takes.
- **Check free disk space before starting agents in parallel.** Every
  worktree, virtual environment (venv), build, and test run writes to the
  same disk as Claude Code's temporary directory, and when it fills, every
  agent stops at once. Before starting a batch of agents, run `df -h /` and
  start no more than the disk budget in
  [`docs/codebase.md`](docs/codebase.md#saving-disk-space) allows. Tell
  every agent in its brief to stop and report when free space drops below
  1 GB.
- **Remove your own worktrees when their work is done.** Delete a
  worktree's `target/` once its pull request is open, and remove the
  worktree, its local branch, and any venv the agent left in the scratchpad
  when the pull request merges or closes. The steps are in
  [`docs/codebase.md`](docs/codebase.md#saving-disk-space). Remove only
  worktrees you or your agents created.
- **Find code with the `LSP` tool and read only the lines you need.** When
  the `LSP` tool is available, use
  it to find definitions and references rather than grepping and then reading
  whole files. Read the line range you need rather than the whole file. Every
  read stays in the agent's context and is re-read on each later turn.

## Working with the maintainer

- Ask questions in your reply, not through a question dialog. A dialog stops
  every background agent until someone answers it. Write each decision as a
  short numbered item with the options and your recommendation, hold only the
  work that depends on it, and keep the rest moving.
- In a planning or review session, "go ahead" moves the plan, the issues, or
  the design docs forward. Write code only when the session is about
  implementation, and ask when you cannot tell.
- Do not end a turn with a status list while known tasks you can do remain
  (for a subagent, tasks within its brief). Stop only when every open item
  waits on the maintainer: a review, a merge, or a decision.
- Check state again before you act on it. Hours can pass between messages
  and other agents work in this repository meanwhile, so a branch position,
  the number of changed files, a package version, a tag, or a workflow
  setting you saw earlier may be wrong now. Say so when a fresh check
  contradicts something said earlier.
- **Start text you post with the name of the model that wrote it.** When you
  post a comment, open an issue or a pull request, write a review, or post
  similar text on our GitHub repositories (`citry-dev` and
  `django-components`), put the model name in parentheses on the first line,
  such as `(Opus 5.5)`, then a blank line, then the text. Leave the prefix out
  only when the maintainer tells you to post in their name. Before you post
  anywhere else, ask whether to post in the maintainer's name (no prefix) or
  as the agent (with the prefix). Brief subagents that post with the same
  rule.
- Do not merge a pull request unless the maintainer explicitly tells you to
  merge it; the maintainer reviews every pull request first. Open it ready
  for review and list it in your report. When the scope of a merge
  instruction is unclear, ask which pull requests it covers.
- **Offer to drive a well-documented routine task to completion.** Once a
  routine task, such as a release, has been done at least once and its steps
  are written down in full, you may offer to carry the next one through to
  the end: open and merge its pull requests, publish, and similar steps. Do
  it only after the maintainer grants that permission explicitly for that
  task, and only for what was granted. The grant ends when the task is done.

## Sibling repositories

Two private repositories are usually cloned beside this checkout:
`citry-dev/citry-ops` (outreach, metrics, content) and
`citry-dev/citry--security` (private security work). A session started here
does not load either sibling's `CLAUDE.md`.

- Before you work in either repository, read its own `CLAUDE.md`. When you
  brief a subagent to work there, name that file in the brief.
- Log a hole in a released version, and any decision it needs, in
  `citry--security`'s `TRACKER.md` section 8, and keep it out of this
  repository, `citry-ops`, and any public place. Mechanism 7 step 5 says how
  to handle each kind of hole.
- Both sibling `CLAUDE.md` files copy, in shorter form and under their own
  headings, "Delegating to subagents and workflows", "Working with the
  maintainer", and "House style" from this file. When you change one of
  those sections here, carry the change over in the same session, or name
  the follow-up in your report.

## What this project is

Citry is a fully typed frontend framework for Python with server events and
Vue. Its HTML component engine uses
Vue-like `<c-*>` tag syntax. The core logic lives in **Rust crates**
under [`crates/`](crates/) and is exposed to host languages through thin
bindings.
**Python is live** (via PyO3/maturin, shipped as the `citry_core` package);
JS, PHP, and Go are planned. Rust is the single source of truth: a behavior
is defined once in a crate and surfaced to every language.

The active frontier is the **V3 template parser** in
[`crates/citry_template_parser/`](crates/citry_template_parser/). V3 is the
HTML-like `<c-*>` tag syntax described in [`README.md`](README.md). See the
agent INDEX for the V1/V2/V3 version model.

This is a monorepo. Per-language packages live under [`packages/`](packages/);
dev/build/release conventions are documented in
[`docs/codebase.md`](docs/codebase.md).

## High-risk areas - require a prior-art check before redesign

If a change touches one of these, survey existing implementations and tests
first, and lead your proposal with what you searched (see Mechanism 1).

- **The Pest grammar**
  ([`crates/citry_template_parser/src/grammar.pest`](crates/citry_template_parser/src/grammar.pest)).
  Rule **atomicity changes cascade** to called rules and have repo-wide
  effects. Before proposing or changing grammar or template-syntax behavior,
  read the complete grammar trio:
  [`grammar.pest`](crates/citry_template_parser/src/grammar.pest),
  [`grammar.rs`](crates/citry_template_parser/src/grammar.rs), and
  [`template_grammar.md`](docs/design/template_grammar.md). Do not infer the syntax contract from
  parser code or tests alone. Read the gotcha below before touching it.
- **The AST structs**
  ([`crates/citry_template_parser/src/ast.rs`](crates/citry_template_parser/src/ast.rs)).
  Types marked `#[pyclass]` are the **Python contract**, mirrored by hand in
  [`packages/py/citry_core/citry_core/_rust.pyi`](packages/py/citry_core/citry_core/_rust.pyi).
- **The compiler output format**
  ([`crates/citry_template_parser/src/compiler.rs`](crates/citry_template_parser/src/compiler.rs)).
  The generated source string is a contract consumed by Python-side runtime
  node classes. Shape changes break the runtime.
- **The `LangImpl` trait and per-language impls**
  ([`src/lang/lang.rs`](crates/citry_template_parser/src/lang/lang.rs) and
  `src/lang/{python,js,php,go,rust}.rs`). Changes must stay consistent across
  all five host languages.
- **The PyO3 glue**
  ([`crates/citry_core_py/src/lib.rs`](crates/citry_core_py/src/lib.rs)).
  Defines exactly what Python sees.
- **Workspace dependencies.** New Rust deps must be pinned in the root
  [`Cargo.toml`](Cargo.toml) `[workspace.dependencies]` and referenced with
  `workspace = true` in crates. See [`docs/codebase.md`](docs/codebase.md).

Routine bug fixes, test additions, and doc edits do not need this gate.

## Mechanism 1 - prior-art header for high-risk designs

When designing a change in one of the areas above, lead with a "Prior art"
section naming the files, functions, and tests you searched and what already
exists. Cite `file:line` for anything load-bearing. Empty prior art is fine,
say so explicitly ("checked X, Y, Z; nothing exists"). Reach across crates,
not just the one you started in.

When a docstring, `.pyi` stub, or README seems to constrain the answer,
**open the actual Rust source and confirm**. In this repo the implementation
is authoritative; stubs and prose can lag behind it. The same applies in
reverse: before editing a doc or docstring, read the code it describes. A
confidently-worded but stale or wrong claim is worse than no doc at all.

## You own every downstream artifact your change touches

When you change something, you are responsible for updating **everything that
goes stale because of it**, across the whole codebase, not just the file you
started in. A schema change means the reference validator, the producer, every
consumer, the fixtures, the tests, the spec, and the design docs all move in
the same change. "I only touched the JSON, the Python validator is not my
problem" is wrong: leaving a downstream artifact on the old shape is drift, and
drift is a defect. Before calling a change done, walk its blast radius (the
cross-binding audit in Mechanism 4 is one instance of this) and either update
each stale artifact or record explicitly, in the change and to the user, what
you deliberately left for a later stage and why. The only reason to skip a
downstream update is an explicit decision to defer it (a later phase, a
separate task you name); silence is not deferral.

## Mechanism 2 - plan mode for structural changes

Present a written plan (via `ExitPlanMode`) before editing when the change:

- Adds or alters a grammar rule, or changes any rule's atomicity
- Changes an AST struct shape or any `#[pyclass]` surface
- Changes the compiler output format
- Adds or changes a `LangImpl` method
- Adds or changes a PyO3-exposed function/class

The plan must include: prior art, the chosen design, one or two alternatives
considered and why rejected, and what result would show the chosen design is
wrong. This applies even when the user has not explicitly asked for plan mode.

## Mechanism 3 - when you fix a bug, sweep for the whole class

A bug is rarely unique. Once you understand the root cause, reduce it to a
greppable signature (the leaky idiom, the missing guard, the unchecked
iteration order) and search all of [`crates/`](crates/) for siblings, then
fix them in the same pass or note explicitly what you left out of scope.
When the pattern is something *users* can also hit (in their own components
or extensions), close the loop with a docs note or docstring warning so it
does not get reintroduced.

Concrete examples from this codebase (session 9.1.x): a non-deterministic
`HashSet`-into-codegen bug in the compiler, and the Pest implicit-whitespace
cascade. Both were single symptoms of a broader pattern worth sweeping for.

## Mechanism 4 - cross-language / cross-binding consistency audit

The parser, AST, and compiler form a **contract that spans five host
languages plus the Python bindings**. When a change touches that contract,
the work is not done until you have enumerated and classified everything that
must move with it. Produce the list explicitly in the plan:

- The five `src/lang/*.rs` implementations (Python is fully implemented;
  JS/PHP/Go/Rust are structural stubs, so note which need real work vs a stub
  update)
- The PyO3 registration in [`citry_core_py/src/lib.rs`](crates/citry_core_py/src/lib.rs)
- The `_rust.pyi` type stub
- The Python wrapper module under
  [`packages/py/citry_core/citry_core/`](packages/py/citry_core/citry_core/)
- The Rust tests and the Python tests

Partial migrations of a cross-binding contract produce silent drift that no
single grep will catch. Walk the callers, not just the keyword.

## Mechanism 5 - when something doesn't work, read the source before guessing

When code behaves unexpectedly, stop and read the relevant source. Do not
guess-and-patch in a loop. Concretely:

1. **Reproduce minimally.** Print the actual values, types, and data
   structures involved. One targeted print beats five speculative edits.
2. **Read the API you're calling.** If a Pest rule doesn't match, read the
   grammar and the rules it calls. If a PyO3 value comes out wrong, read the
   conversion in `citry_core_py`. If a cache doesn't invalidate, read the
   cache. The answer is almost always in the source, not in another retry.
3. **Only then fix.** Once you understand the mechanism, the fix is usually
   obvious and small. If the fix feels complex or hacky, you probably haven't
   found the real cause yet; go back to step 1.

The anti-pattern is "it didn't work, let me try something else" repeated
three times, each attempt adding complexity. The correct response to "it
didn't work" is "why?", and the answer is in the source.

## Mechanism 6 - review goes to a separate agent, never self-review

Reviewing your own substantive work is superficial by construction: you
re-read it with the same assumptions that produced it, so you miss exactly
what you missed the first time. When work needs checking before you present
it as done - a design or exploration report, a recommendation, a non-trivial
change, any claim you are about to call settled - **dispatch a separate agent
(or a Workflow review stage) to review it adversarially.** Brief the reviewer
to hunt for holes, missed cases, untested assertions, and wrong claims, not to
confirm; name the artifact and its sources; point it at the parts of
`CLAUDE.md` that apply (tell a Workflow review stage to read the whole file
first); run it at **high or greater** effort. Fold its findings back before delivery.

- **"Self-critique before delivery" means route the critique to a fresh
  agent**, not reread your own output. The fable-mode skill's final step is
  satisfied only by an independent reviewer.
- **A found-nothing review is trustworthy only when an independent agent ran
  it.** Your own "looks good" is not evidence.
- **Substantive prose gets its own review pass.** When substantive work creates
  or changes any kind of text covered by the House style below, the independent
  reviewer must review that prose separately against those rules. Give the
  reviewer every changed file and draft that contains prose. Include untracked
  files and any text that will be delivered or posted directly. The reviewer
  must list everything it checked, then quote each problem with a proposed
  replacement or state explicitly that it found none. A general technical
  review does not satisfy this rule unless it reports the prose pass separately.
  Trivial typo-only changes are exempt.
- **User-facing text also gets a cold read.** When work creates or
  substantially rewrites a docs page, README, or public docstring, a separate
  agent reads it as a first-time reader, using the saved reviewer in
  [`.claude/agents/docs-cold-reader.md`](.claude/agents/docs-cold-reader.md).
  Give it the changed pages and the base revision to compare facts against.
  It reports unclear, out-of-order, dense, or jargon-heavy passages, long
  headings, and changed facts, then runs the prose pass above.
- **Prove uncertain behavior, do not assert it.** A claim that some mechanism
  "is enough" or "is not needed" is a hypothesis until a harness or a walked
  edge case (the teleport-out-of-subtree case, the empty input, the concurrent
  render) has tried to break it. Enumerate the cases that would disprove the
  claim and check them; if you cannot check one, say so and mark it unproven.

## Mechanism 7 - a security pass for anything that reaches the browser

Citry turns Python values into HTML, CSS, JavaScript, and browser actions, so
a feature can let data run in the visitor's browser without anyone noticing.
When a change adds or alters how a value reaches the page (template syntax,
attribute or tag handling, a keyword argument, an extension hook, a cached
render, or an Events action), check its security before delivery. Start by
noting which of these places the change touches; steps 1 to 3 and the step 4
brief use that list:

- **Text and markup.** `{{ }}` output, `Markup`, `<c-raw>`, slot content,
  `v-html` and Vue bindings that set a DOM property, and the HTML a Vue
  fragment or an Events `Render` action inserts after the page has
  loaded. HTML that Citry parses and writes again must mean the same
  after the rewrite.
- **Attribute names, not only values.** A `c-bind` spread or a Citry UI
  `attrs=` argument (and the other `*_attrs=` arguments) lets data choose
  the name. A data-chosen name can add an `on*` handler, set a DOM
  property such as `innerHTML`, or contain a form feed or other control
  character, which the browser reads as the end of the name. In a
  component with `js`, Vue reads some names itself instead of writing
  them: `ref`, `ref_for` and `ref_key` make Vue store the element in the
  component's own value of that name.
- **URL attributes.** `href`, `src`, `action`, `formaction`, `srcset`,
  `xlink:href`, `href` on a MathML element (which WebKit and Firefox
  open like a link's when a visitor clicks it), the URL in
  `<meta http-equiv="refresh">`, and the `to`, `from`, `by` or `values`
  of an SVG `<set>` or `<animate>` that changes a link. A `javascript:`
  URL runs code, and a `data:` URL can open a document that runs code.
  WebKit renders a `data:` document as HTML when it cannot display the
  type, including a type written with a control character in it, and
  Chromium keeps a tab or line break written inside a `data:` URL.
- **Embedded documents.** An `iframe srcdoc` value, or a `data:` document
  opened in a frame, by a link or by a form, is a whole page with its own
  scripts and its own embedded documents.
- **Tag names.** `<c-element>` and the Citry UI components that take a
  tag. A data-chosen `script`, `style`, `plaintext` or `iframe` changes
  how the browser reads the element's content, and `base`, `meta` or
  `link` changes how the page loads. A data-chosen `svg` or `math` (and
  `mglyph` or `malignmark` inside a MathML text element) switches the
  browser into SVG or MathML parsing, where `<style>`, `<noscript>` and
  similar elements in trusted HTML stop keeping their contents as text.
- **CSS.** `css_data()` values, in the stylesheet Citry generates from
  them and in inline `<style>`, and `:style` bindings. Citry must write
  them so they read the same under any encoding the page declares.
- **JavaScript and JSON.** `js_data()`, the JSON Citry writes into
  `<script>` blocks (Events, i18n and Vue data), Events responses, and any
  value that ends up in a Vue or `$c-tr` expression the browser compiles.
- **Translated messages.** A translated message and the values put into
  it, through `tr()`, `<c-trans>` and the browser i18n runtime.
- **Markers for Citry's browser code.** Render ids, root markers and
  hydration markers. Data must not be able to write one.
- **Event names in `Dispatch` actions.** An Events `Dispatch` action
  fires a bubbling `CustomEvent` on the calling component's first
  element, so every listener for that name runs on the element, its
  ancestors, `document` and `window`, including Vue `@click` handlers
  and `@c-*` bindings that call the server. A name such as `click`, or
  one starting with `citry:`, `vue:` or `vnode-`, would run listeners
  the app never meant to call, so `Dispatch` refuses those names in any
  ASCII letter case, and the browser refuses them again before it fires
  the event. The name must come from app code, never from request data,
  because a custom name still picks which of the app's listeners run.
- **Addresses and keys the browser code takes from the server.** Fragment
  and definition scripts, Events request URLs, and State and locale
  names, which the browser code must look up so that a name such as
  `__proto__` reaches only its own entry. The browser code must also
  resolve the URLs it loads against the page's address, so an injected
  `<base>` tag cannot move them.
- **Navigation.** `Redirect`, `PushUrl` and `ReplaceUrl`, including the
  `Location` header on the no-JavaScript form path, which must not hold a
  control character.
- **Element `id` and `name`.** Citry's browser code must read `window`,
  `document` and form members so that a data-chosen `id` or `name` cannot
  change what it gets.
- **The CSP nonce.** Every path that gives the page's nonce to a script,
  including fragments inserted after the page has loaded.
- **The opt-in output checks** (the `security_csp` and
  `security_javascript` settings).
  They must read attribute values and URLs as the browser reads them. A
  check that reads a value differently lets code through or refuses
  harmless text.
- **Parser rules browsers differ on.** The HTML parser behind Citry's
  output checks does not always build the same page as a browser, and the
  browsers differ from each other. Known cases are the contents of a
  `<select>`, SVG and MathML elements that hold HTML and misplaced end
  tags inside them, the mode a doctype picks for an `iframe srcdoc`
  document (quirks or standards mode), HTML that a script inserts into
  another page or into a `<template>`, Chromium's and WebKit's rules for
  a `</form>` inside a `<template>`, and Chromium's `<noscript>` and
  `</form>` rules together in HTML set on a `<template>`. The output
  checks must read a page every way a supported browser can build it, or
  report a page they cannot read.
- **The page's declared encoding.** A browser reads the page in the
  encoding that a response header or a `<meta charset>` names, and in some
  encodings the same bytes mean something else. In ISO-2022-JP an escape
  byte can hide a closing quote, in Shift_JIS, Big5, GBK and GB18030
  non-ASCII text can hide the `]]>` that ends a CDATA section (a block of
  raw text in SVG or MathML), and in UTF-16 text with a NUL byte after
  each character reads as tags. Citry must write escaped values so they
  read the same under any encoding the page declares, its own responses
  must name `charset=utf-8`, and the output checks must report text whose
  meaning depends on the encoding.
- **Responses Citry serves.** `Content-Type` and its charset,
  `X-Content-Type-Options`, `Cache-Control`, `Content-Disposition` on a
  `Download`, the text of error bodies, and error output shown in the
  page, such as the error fallback.
- **CORS headers.** The `Access-Control-Allow-Origin: *` on the runtime
  routes and on their `404` answers lets any site read whether a URL
  exists, so only public files may carry it.

Then follow these steps:

1. **Name who first supplies each new input.** For every value the change
   accepts, say where it first comes from: the template author, the app's
   Python code, or data from a request or storage. A value the app only
   passes along counts as its original source. Then say what the browser does
   with it: shows it as text, parses it as markup, applies it as CSS, runs it,
   or navigates to it.
2. **Let data fill in text, never choose code.** Escape a value that data can
   supply for the place it lands (HTML text, an attribute, CSS, script, or a
   URL), so the browser treats it as text or data. Data must not choose what
   the browser runs, loads, or navigates to. When a feature needs such a choice
   from data, check it against an allowlist, on the server and again in the
   browser when the browser acts on it.
3. **Apply one check on every path.** Every way the value can render (with and
   without Vue, through extensions, and from a cached render) must apply the
   same check. A check on one path is a hole on the others. Prefer one
   function, in the Rust crate when the logic lives there, that every path
   calls.
4. **Give the independent reviewer (Mechanism 6) a separate security brief.**
   In the brief, name the places from that list that the change
   touches. Ask the reviewer to list every route the new input can take
   to the page and to try to defeat each check in a real browser, with a
   harmless test value whose effect is easy to see. Its report names each
   route as safe, author-only by design, or a hole.
5. **Handle a hole by where it lives.** What you do depends on whether any
   released version has it:
   - **Only in the change you are writing:** fix it in the same pull request
     and list it in the review record under "Fixed during the review"
     (step 7).
   - **On `main` but in no release yet:** fix it publicly in a small pull
     request. Describe it neutrally, as tightening the code, without a
     walkthrough of how to exploit it.
   - **In a released version:** stop, tell the maintainer in your report, and
     do not commit, push, or open anything public that describes it. The
     maintainer opens a private advisory as [`SECURITY.md`](SECURITY.md)
     describes, and the fix is built in that advisory's private fork. Sweep
     for siblings there (Mechanism 3). The fix's regression tests, docs note,
     and changelog entry stay in the private fix until the fix lands on
     `main` for its release, right before the advisory is published. This
     overrides the usual rule to publish those with the change.

   When you can't tell whether a release has it, treat it as released.
6. **Say in the docs when an input is author-only.** When a value is trusted
   because only the template author writes it, the page that documents the
   API must say so, so app authors know not to pass request data into it.
   [`docs/design/trust_boundaries.md`](docs/design/trust_boundaries.md)
   lists who may supply each input that reaches the page; update the
   input's row in the same change.
7. **Record a pass that leaves no hole open.** After the change merges,
   write a short record in [`docs/security/reviews/`](docs/security/reviews/README.md)
   using the template in its README. A hole in a released version follows
   step 5 and [`SECURITY.md`](SECURITY.md) instead, and gets a record only
   after its fix is released and disclosed.

When a review finds a new place where a value reaches the browser, add it to
the list at the top of this mechanism in the same change, or, for a hole in a
released version, when its advisory is published.

## Mechanism 8 - check library code against other frameworks' advisories

Other frameworks and template engines have already shipped security bugs
that Citry could repeat. The maintainers keep a survey of published
security advisories for Vue, Nuxt, Jinja2, Django, Svelte, React,
Angular, Next.js, and others, grouped by kind of bug. It is the advisory
survey report (`reports/259-advisory-survey.md`) in the maintainers'
private security repository, `citry-dev/citry--security`.

When a change alters what code in a published package does (under
`crates/` or `packages/`, not tests, docs, or examples), the independent
reviewer (Mechanism 6) reads the survey, picks the kinds of bug that
could occur in the code the change touches, and checks that the change
does not introduce one. Its report lists the kinds it checked, or says
that none apply.

A reviewer that cannot open the survey says so in its report and
describes what the change touches. The author, or the agent that started
the review, then asks the maintainer which kinds apply. Until someone
with access has done the check, the report lists it as not done.

## Where new agent knowledge goes

When you discover something worth recording, pick **one** location. All of
these are source-controlled and visible in `git status`, which is the point.

| Kind of knowledge | Goes in |
|---|---|
| Operating rule (applies to any task) | `/CLAUDE.md` (this file) |
| Cross-crate architectural fact, contract, or anti-pattern | [`/docs/agent/INDEX.md`](docs/agent/INDEX.md) |
| Deep architecture of a single crate | `/<crate>/docs/agent/INDEX.md` (create lazily) |
| Crate-local pointer ("the grammar lives in X") | `/<crate>/AGENTS.md` |
| Crate-local gotcha specific to one crate | `/<crate>/AGENTS.md` - "Gotchas" section |
| Monorepo dev/build/release convention | [`/docs/codebase.md`](docs/codebase.md) |
| Why a rule exists / post-mortem context | [`/docs/agent/RATIONALE.md`](docs/agent/RATIONALE.md) |
| Per-user or machine-local setting (local paths, tool permissions) | `/.claude/settings.local.json` or `/CLAUDE.local.md` (both gitignored) |

**Pick one location, not two.** If a fact already lives in
[`docs/codebase.md`](docs/codebase.md) or another source-controlled design
document, the agent entry is a one-line pointer, not a copy.

**Do not** write durable project knowledge into the machine-local, gitignored
agent memory store (`~/.claude/projects/<project>/memory/`). That store is for
genuine per-user or machine-local settings only. Architectural facts go in the
source-controlled docs above so the whole team (and future sessions) see them.

When **looking for** knowledge, in order: this file, then
[`docs/agent/INDEX.md`](docs/agent/INDEX.md), then the
relevant crate's `AGENTS.md`, then its `docs/agent/INDEX.md`, then
[`docs/codebase.md`](docs/codebase.md) for dev workflow.

## Repository-specific gotchas

- **Pest implicit-whitespace cascade.** The grammar defines a special
  `WHITESPACE = _{ ... }` rule, which makes Pest auto-skip whitespace between
  elements in *non-atomic* rules. The `template` rule is compound-atomic
  (`${ ... }`) specifically to stop whitespace being silently dropped between
  template elements, and that atomicity **cascades** to the rules it calls
  (`html_comment`, `html_raw`). Changing a rule's atomicity has effects beyond
  that rule. Details in
  [`crates/citry_template_parser/docs/agent/INDEX.md`](crates/citry_template_parser/docs/agent/INDEX.md).
- **Compiler output must be deterministic.** The generated code is a contract
  and may be cache-keyed. Never iterate a `HashSet` into emitted output; dedupe
  while preserving first-seen (source) order.
- **HTML rendering rules.** Void elements stay compact (`<br/>`), non-void
  self-closing expand (`<div></div>`), and `key=""` normalizes to a boolean
  attribute (`True`) on an HTML element, a dynamic `<c-element>`, and
  `<c-if>`; on a component tag and on `<c-slot>` data it compiles to `""`,
  and only a bare `key` is `True`.
- **Rust nightly toolchain** (edition 2024), pinned in
  [`rust-toolchain.toml`](rust-toolchain.toml).
- **maturin module mapping.** The Python extension is built with
  `module-name = "citry_core._rust"`; see
  [`packages/py/citry_core/pyproject.toml`](packages/py/citry_core/pyproject.toml)
  for why.
- **The PyO3 surface is registered in
  [`citry_core_py/src/lib.rs`](crates/citry_core_py/src/lib.rs).** Each Rust
  capability is added as a submodule of `_rust`: `template_parser`
  (`parse_template`/`compile_template` plus the AST classes), `vue` (the Vue
  compiler and server renderer), `html_transform`, `i18n`, `safe_eval`, and
  `template_formatter`. That list is exactly
  what Python sees, so keep it in step with the
  [`_rust.pyi`](packages/py/citry_core/citry_core/_rust.pyi) stub.
- **Python dependencies have one owner in the uv workspace.** A package's
  test-only dependencies live in that package's `[dependency-groups].dev`;
  runtime dependencies and extras live on the package that imports them.
  Root `[dependency-groups].dev` is only for repo-wide tooling such as ruff,
  mypy, and maturin. `uv sync --all-packages` installs every workspace
  member's dev group into the shared environment, so do not mirror a package
  dependency at the root. Refresh `uv.lock` after a declaration change, and
  grep CI workflows when changing a pin because a job may select groups or
  extras explicitly. This is the landed uv workspace model from
  [#8](https://github.com/citry-dev/citry/issues/8).
- **The C3 logo is drawn once and generated everywhere else.** The artwork is
  two SVGs in [`docs_site/static/img/`](docs_site/static/img/); every PNG the
  project ships (favicons, the README wordmark, the profile picture, the VS Code
  icon) is a screenshot of one of them produced by
  [`docs_site/scripts/icons.py`](docs_site/scripts/icons.py), so an
  image-editor export is overwritten on the next run. To place the logo in a
  page, use `<c-citry-mark />`
  ([`brand.py`](docs_site/_internal/components/brand.py)) rather than pasting
  the path data. Sizes, the lockup proportion, and what has to be uploaded by
  hand are in [`docs/codebase.md`](docs/codebase.md) ("Brand assets").
- **A README that ships outside the repository needs absolute URLs.** PyPI and
  the VS Code Marketplace render these files on their own domain, where a
  repo-relative link or image 404s while looking fine on GitHub. The
  `published_readme_links` validator fails the gate on one.
- **Text that outlives a commit links to a commit or tag, never to `main`.**
  A blog post, a release note, a changelog entry, or an archived docs version
  keeps its links forever, while `main` keeps changing. A link such as
  `raw.githubusercontent.com/citry-dev/citry/main/...` breaks as soon as the
  file moves or is deleted, so the repository could never be cleaned up
  without breaking old pages. Point these links at a commit SHA or at a
  release tag (such as `citry@0.6.0`) that exists when the text is published.
  Links in the live docs site and in files read only on GitHub may follow
  `main`.
  - A package's own README (for `citry`, the root `README.md`), its
    `CHANGELOG.md`, and the URLs in its `pyproject.toml` or `package.json` are
    the exception. Write `main` links there. Each publish workflow rewrites
    them to the package's release tag before it builds the package, and
    creates that tag right after publishing (see
    [`docs/codebase.md`](docs/codebase.md#images-and-links-in-a-published-readme)).

## Code conventions

- **Rust:** `cargo fmt` and `cargo clippy` must pass. Edition 2024, nightly.
- **Python:** `ruff` (line length 119, `select = ["ALL"]` with a curated
  ignore list) and `mypy` (strict for `citry_core.*`). Config in the root
  [`pyproject.toml`](pyproject.toml).
- **Imports at the top, not inline.** Put imports in the standard place at
  the top of the file. Only move an import inline (lazy) when there is a
  concrete circular dependency or a measured issue. Do not defensively
  lazy-import "just in case."
- **Inline comments explain intent, not mechanics.** Comment as you write, not
  as a pass afterwards. Each meaningful step gets a short comment on *why* it
  exists: why this approach, why this guard, why this value, why here rather
  than a step earlier. One line is almost always enough, and the code beside it
  already says *what* it does, so do not restate it.

  Reach for a comment even when the line looks self-explanatory, because the
  reason a step is there is rarely visible from the step itself. A reader (or
  a later agent) following a function should be able to track the flow from
  the comments alone and see why one step leads to the next. Concretely, say
  what makes this branch the one that fires, what would break without the
  guard, where a magic value came from, and what the caller is relying on.

  ```python
  # The engine hands us bytes, and a lone surrogate here would only
  # surface much later as a render failure, so reject it at the door.
  if not text.isascii() and _has_lone_surrogate(text):
      raise ValueError(...)
  ```
- **Name booleans and flags as positive actions.** Prefer `restart=True`
  over `suppress_restart=False`; double negatives (`not suppress_restart`)
  are harder to read than direct positives.
- **New or changed behavior comes with tests.** Tests are the primary
  evidence the change works and the guard against regressions. Prove each
  rule once, at the boundary that owns it, with representative cases rather
  than every combination (see
  [Adding a verification step](#adding-a-verification-step)).
- **Avoid verification and benchmarking rabbit holes.** Match the evidence
  budget to the risk and reversibility of the decision. For UI, content,
  prototypes, and other work that can be inspected and adjusted quickly,
  prefer a focused correctness check followed by implementation and live
  iteration. Before starting a benchmark matrix, state the decision it will
  change, its acceptance threshold, and a time or sample budget. Do not expand
  the matrix merely because more combinations can be measured, and do not run
  an extended sweep expected to take more than five minutes without explaining
  why targeted checks are insufficient and confirming the extra cost with the
  user. Stop once the next reversible decision has enough evidence. This does
  not waive required final gates; it prevents exploratory measurement from
  delaying the implementation those gates are meant to protect.
- **Docs tests cover machinery, not page content.** Tests under
  `docs_site/tests/` use synthetic inputs to verify the renderer, builder,
  components, and guard implementations. Do not lock a user-facing Markdown
  page's wording, headings, journey order, links, example output, or snippet
  membership into pytest assertions. Validate content-wide requirements with
  a registered guard under `docs_site/_internal/guards/`, and report the
  Markdown source and line so a content author can fix the page without
  hunting through test files. An executable example that needs automated
  validation must opt in to a general guard; do not hard-code its page in a
  test.
- **Pass event and input values into workflow scripts through `env:`.** In
  a GitHub Actions `run:` or `github-script` block, do not write
  `${{ github.event.* }}`, `${{ github.head_ref }}` or `${{ inputs.* }}`
  into the script (`github.event_name` is fine). GitHub pastes the value
  into the script text before the step starts, so a branch name or pull
  request title becomes part of the code. Pass the value through the
  step's `env:` block and read it as `"$NAME"` in a shell script or
  `process.env.NAME` in `github-script`. Do the same for step and job
  outputs that carry such a value.
- **A Dependabot-only job checks who opened the pull request.** Test
  `github.event.pull_request.user.login == 'dependabot[bot]'`.
  `github.actor` names the user who started the first run, not the
  author, so add it only when the job also needs to know who started the
  run, as `repo--dependabot-relock.yml` does to read Dependabot's secrets.
- The
  [`workflow_run_expressions`](scripts/validators/workflow_run_expressions.py)
  validator fails the gate when a `run:` or `script:` block in a workflow
  or composite action contains one of the three values above. It does not
  follow a value through a step or job output, and nothing checks the
  Dependabot rule, so both rest on review.
- **Pin a third-party action to a full commit SHA** with its tag in a
  comment, such as `actions/checkout@<40-hex sha> # v7`. Dependabot
  proposes updates from that comment, and the `workflow_action_pins`
  validator fails the gate on a tag or branch reference. A few SHAs are also
  named in `scripts/validators/toolchain.py` and move with it. See
  [Pinning GitHub Actions](docs/codebase.md#pinning-github-actions).
- **Version numbers use full major.minor.patch format.** Write `1.3.0`, not
  `1.3`, in changelogs, commit messages, and anywhere a version is
  referenced.
- **Contract versions: `citry-ui` stays at 1, other packages follow the
  rules.** A contract version is the number Citry writes into stored or
  exchanged data (protocol, schema, manifest, cache payload, render cache,
  runtime compatibility) so the code reading it can tell which format it got.
  For `citry` and every package at 1.0.0 or later, follow [Contract
  versions](docs/codebase.md#contract-versions). In a package still below
  1.0.0 (`citry-ui`), keep every contract version at `1`: when a format must
  change incompatibly, edit version 1 itself and update every producer,
  consumer, fixture, test, and current doc together, unless the user
  explicitly directs otherwise. Tests of the version-check code itself may use
  made-up version numbers.
- **Follow the shared-worktree testing practice.** The authoritative workflow
  is [`docs/codebase.md`](docs/codebase.md#testing-practices-in-a-shared-worktree):
  run focused checks while implementing, then the fast repository profile once
  the touched surfaces settle. Only the primary integration owner runs the full
  coverage profile, once the shared worktree is quiet and the integrated work is
  ready for handoff, a pull request, or release. Subagents and reviewers report
  their focused evidence and do not start duplicate repository-wide gates unless
  they were explicitly assigned integration ownership.
- **Read the gate's own report, not the shell's exit code.** Two things about
    `scripts/check.py` cost a wasted run every time they are forgotten:
  - **A failing phase carries its output in its `details` field.** With
    `--reporter agent` the JSON is
    `{"status", "profile", "durationSeconds", "phases"}`. Every phase includes
    `{"name", "command", "status", "durationSeconds"}`; a failing one also adds
    `"exitCode"` and `"details"`, and `details` holds the tail of that phase's
    real output: the failing test names, the mypy errors, the coverage summary. Read it before
    re-running anything by hand. There is no `output`, `stdout`, or `stderr`
    key, so looking for one and finding nothing means the key is wrong, not
    that the report is empty.
  - **Take the verdict from the JSON's top-level `status`.** Piping the command
    through `tail`, or following it with an `echo`, makes the shell report that
    last command's exit status instead, so a failed gate reads as a pass.
    Redirect to a file and read `status`. Reaching for the pipeline's own
    status is shell-specific and easy to get wrong: this repo's shell is zsh,
    where it is `$pipestatus[1]`, while `${PIPESTATUS[0]}` is the bash spelling
    and expands to nothing here.

  The `pytest` phase also fails when total coverage drops below
  `fail_under` in [`pyproject.toml`](pyproject.toml), with every test passing.
  This applies to the `full` profile; the `fast` profile deliberately omits
  coverage. The `details` field distinguishes the two cases; treat a coverage
  shortfall as a call for tests, and lower the ratchet only as a deliberate,
  stated decision.
- **A green local gate does not promise a green CI gate.** CI runs on Linux
  from a lockfile, and a developer machine differs in two ways that each hide a
  real failure:
  - **mypy prunes branches for the platform it runs on**, so a
    `sys.platform == "linux"` branch is never checked on macOS and its type
    errors surface only in CI. Run the mypy phase a second time with
    `--platform linux` before calling a change done.
  - **A locally installed extra masks a missing declaration.** `uv sync
    --locked --all-packages` installs each package's `[dependency-groups].dev`
    and no extras, so a test importing something that only the root `docs`
    extra provides passes locally and fails collection in CI. A package's
    test-only import belongs in that package's own dev group.
- **Don't preserve incorrect behavior to keep tests passing.** When a fix makes
  the more correct choice, update the failing tests to match the new contract,
  and call the update out explicitly. A failing test under a deliberate change
  is usually evidence the test encoded the old bug. If you cannot articulate
  why the new behavior is more correct, reconsider the change. (Session 9.1.x:
  the whitespace fix made HTML-comment values symmetric and made `<c-raw>`
  attribute rejection explicit; the comment and raw tests were updated to the
  corrected contract, not worked around.)
- **Authoring parser/compiler tests: observe, then lock.** These tests assert
  exact ASTs or exact generated strings. Author them by running the
  parser/compiler on representative inputs, observing the real output, then
  locking it into the assertion. Do not hand-compute token offsets or codegen
  strings from memory. A throwaway exploration harness (deleted afterward) is
  the established way to capture the output.
- **Component `template` / `js` / `css` / `messages` are multiline strings.** Write these
  class attributes as multiline triple-quoted strings (`"""` or `'''`) with the
  HTML/JS/CSS/FTL on its own lines, never flattened onto one line, even when short.
  Assign one literal directly. Do not build an asset with implicit adjacent-string
  concatenation.
  This holds in real component files and in docs examples alike (it reads better
  and matches how components are actually authored). Inside template strings,
  when a tag carries more than two attributes (or any long attribute), break
  the tag so each attribute sits on its own line, with the closing `>` on its
  own line at the tag's indent.
- **Order component members from inputs to output.** Put nested `Kwargs`,
  `Slots`, and `State` schemas first, event handlers next, data methods such as
  `template_data()` next, then `template`, `js`, and `css`. A component-owned
  `messages` or `messages_file` declaration is always the final member of that
  component class. A source-owning component declares
  `I18n.messages_locale` near its nested schemas; do not duplicate those
  source messages in a Python fallback table. Keep helpers beside the behavior
  they support without reversing that overall direction.
- **Extensions compose through public values, not pair-specific bridges.** An
  extension must not add fields to another extension's component config, change
  another extension's callback signature, import its private state, or add a
  special branch for one named peer. Pass ordinary public values through the
  receiving extension's existing contract instead. A core hook is appropriate
  only when every extension can use the same rule. See
  [`docs/best-practices/component-authoring.md`](docs/best-practices/component-authoring.md#compose-extensions-through-public-values).
- **Pass root provided values through `render(provides=...)`.** A direct nested
  `render()` call starts a new tree and does not inherit provided values from
  the function that called it. Pass every required value again so the call's
  output depends on its visible inputs, not its call site. See
  [`docs/best-practices/component-authoring.md`](docs/best-practices/component-authoring.md#pass-provided-values-explicitly-at-render-roots).
- **Follow the component authoring guide.** Component source layout, nested
  schemas, Python-to-browser naming, headless/styled separation, template
  attribute order, CSS formatting, and the specification gate live in
  [`docs/best-practices/component-authoring.md`](docs/best-practices/component-authoring.md).
- **Public docstrings become the API reference.** The docs build renders every
  public `citry.*` symbol's docstring into its reference page (via griffe), so
  author it for a first-time reader: a one-sentence summary on the first line,
  then Google-style sections (`Args:`, `Returns:`, `Raises:`, `Attributes:`,
  `Example:`). Cross-reference another symbol with the bracket form
  ``[`Text`][citry.Symbol]`` using a real `citry.*` path (a member path works
  too); an unknown key silently drops to plain text. Full guidance is the
  "Writing docstrings" section of
  [`docs_site/content/community/development.md`](docs_site/content/community/development.md).

## CI, releases, and new verification steps

### Waiting on CI or release runs

Wake up on the first failure, not when every run has finished. A background
command that polls `gh run` until every run finishes hides an early failure
behind the slowest run. So every background command that waits on CI or a
release must:

- exit as soon as any run or job finishes with a failure, a cancellation, or
  a timeout; and
- exit after at most 20 minutes even when nothing has changed, so you wake
  and check a slow or stuck run (a hung job never fails on its own).

When you wake, read the failed jobs right away, even inside runs that are
still going (`gh run view <run-id> --job <job-id> --log-failed`). Then start
a new background command on the runs that are still going, and repeat until
every run that can still reveal a related failure has finished, or a failure
already makes waiting for the rest pointless. Use the wait to group the failures and
reproduce them locally, but still fix them in one pass, as the next section
describes.

### When CI fails

Do not use CI as a debugger that shows one failure at a time. When CI fails:

1. Inspect every failed job and read each job's complete failure output.
2. Group failures by root cause before editing.
3. Reproduce locally where practical.
4. Fix the complete known failure set in one coherent pass.
5. Run focused checks for the affected surfaces.
6. Send the settled candidate through the required full gate.

Do not push a commit for each new symptom while the remaining results can
still reveal related failures. Wait for those results, then push one
corrective commit for the whole known set.

### Adding a verification step

Treat the time and maintenance cost of every test, validator, generated file,
CI job, qualification step, and release gate as part of its design. More
verification is not automatically better. Before adding or widening one,
state:

- the concrete user-facing contract or failure it protects;
- the least expensive boundary that can prove that contract;
- when it runs and how often;
- its expected effect on the local feedback loop, ordinary CI, and the
  release critical path;
- which existing build output or evidence it can reuse; and
- which independent work can run concurrently.

Prove an invariant once, at the boundary that owns it. Repeat the proof at
the unit, integration, distribution, and release layers only when each layer
can fail in a distinct way. Prefer representative boundary cases over an
exhaustive cross-product when a parser, type checker, schema, or lower-level
test already proves the general rule. Remove or combine scaffolding whose
maintenance and runtime cost outweigh the failure it can catch.

Before implementing a mandatory step expected to add more than one minute to
the longest routine CI or release path, or any step that creates a publish,
source-update, and requalification cycle, call out the cost in the plan and
get the user's explicit agreement. A safety improvement is incomplete when it
makes routine changes or releases disproportionately slow. Reuse work, narrow
the proof, move it earlier, or run independent work concurrently until the
workflow stays practical.

### Promoting and releasing

Before promoting or releasing a large change, map the whole operation: the
commits to promote, the packages and versions to publish, their dependency
order, the required local gates, the required CI checks, and the final public
verification. State any step expected to take significant time.

Prefer one clean release candidate over a chain of incremental release
commits, and keep these stages separate:

1. Stabilize the complete source change.
2. Pass the local integration gate.
3. Promote the settled candidate.
4. Pass the required exact-SHA CI checks.
5. Publish packages in dependency order.
6. Verify each published artifact once from a clean consumer environment.
7. Run exceptional post-release source updates in one non-blocking batch,
   only when their values could not be prepared in the qualified candidate.

Repository-wide checks follow the shared-worktree testing practice above.
Run the required exact-SHA CI gate on the final release candidate. A small
follow-up reruns the checks its risk requires and any mandatory final gate,
not unrelated qualification work that already passed.

Prepare every knowable release value and generated surface in the release
candidate before qualification, including versions, filenames, hashes,
runtime tuples, and metadata. Change the source after publication only for a
value the registry assigns that cannot be known beforehand, and keep that
work off the path to the final tag. Post-release checks confirm that
registries and deployments serve the qualified bytes; they are not the first
place package correctness is proved.

Release evidence counts only for the exact set of package versions it
tested (the package and every dependency it installs), not for a commit that
once passed locally:

- **Prove the exact dependency closure before the first tag.** The candidate
  must pass distribution qualification in a clean environment that installs
  built artifacts, never workspace or editable installs. Resolve an
  unselected dependency from its public registry. When the dependency is
  selected in the same release, qualify against wheels built from that exact
  release commit so independent builds can run concurrently. During
  promotion, publish and verify the exact files built for the dependency's
  release candidate before starting the packages that depend on it.
- **Invalidate stale evidence after a late release correction.** If a
  package version, dependency constraint, release lock, browser runtime
  tuple, distribution verifier, or release-coupled test changes after a green
  gate, stop before tagging. Recalculate the affected package and its
  dependents, and rerun their focused checks plus every mandatory exact-SHA
  gate from the corrected state. The earlier full gate is not evidence for
  files or dependency bytes it did not test.
- **Keep release-coupled values single-sourced.** Tests must derive versions, ABI
  tags, and artifact filenames from the owning manifest, runtime manifest, or
  build metadata, then validate their relationships and immutable public
  artifacts. A test never repeats the current version or wheel URL as a
  second literal. When public-registry evidence is required, fetch it in the
  release workflow and pass it into a deterministic validator; unit tests use
  synthetic registry payloads instead of network access.

## House style

- **Plain, direct language is the default everywhere.** Unless the requester
  asks for a specific register, style, or exact format, use plain language in
  every kind of text: replies, plans, reports, agent instructions, design docs,
  specifications, issue and PR text, code comments, docstrings, error messages,
  and user-facing documentation. The writing guide below adds page-level
  rules for user-facing text; it does not limit this default to that text.
  State who acts, what they do, what they act on, and why it matters. Prefer a
  sentence that explains the action over an abstract noun phrase that merely
  labels it. This is an open-source project, so write for a first-time visitor:
  the text must make sense to someone reading the codebase for the first or
  second time. Concretely:
  - Prefer plain words over compiler/CS jargon ("computed once and reused"
    over "memoized"; "pre-render the constant parts" over "fold"; "drops the
    least recently used entry" over "LRU eviction").
  - Describe through actions, not nouns, and lead with the data flow (who does
    what to what). A noun-centric label leaves the reader to deduce the flow;
    the action states it. "The server sends the browser this JSON" beats "the
    server-to-browser manifest"; "the browser checks the manifest before using
    it" beats "manifest validation". State the verb instead of packing it into
    a noun phrase the reader has to unpack ("ownership manifest emission
    ordering" -> "the server writes the manifest before the later blocks
    run"). This is why docs that open with a noun definition read as hard to
    skim: the reader still has to reconstruct what happens.
  - Do not coin a vague adjective and then reuse it as the name of a thing
    ("flat function", "folded body", "the const-keyed body"). The adjective
    means nothing to someone who did not build it. Say what the thing is or
    does: "a Python function generated from the body" rather than "a flat
    function"; "the body with its constant parts already computed" rather than
    "the folded body". This applies to inline code comments as much as to docs.
  - A project-specific term (a pass name, a cache name, a struct role) is
    fine, but the first mention **in each file** must say in one plain
    sentence what it means or does. After that, use the term freely.
    Never stack two unexplained terms into one phrase ("const-keyed body
    cache", "per-signature specialization").
  - The test: would the sentence still mean something to a reader who has
    not opened any other file? If not, unpack it or add the one-line
    explanation.
- **Use the Events spec as the internal-doc reference and public-facing checklist.**
  [`packages/protocol/events/v1/spec.md`](packages/protocol/events/v1/spec.md)
  demonstrates how a protocol or design document can stay precise without
  reading like committee paperwork:
  - Start with what happens and why the reader needs it. Put the motivating
    problem before a glossary, implementation conditions, or record names.
  - Use numbered cases when each case needs its own code example. Show the
    smallest template or data fragment that proves the point; omit class and
    setup scaffolding that does not change the explanation.
  - Introduce a term only when the reader reaches the relationship it names.
    Define it through an action and, when two terms are easy to confuse, state
    the one difference that separates them.
  - Keep the welcoming walkthrough separate from the exact interfaces and
    validation rules. A casual reader can stop after the first part, while an
    implementer can continue without losing precision.
  - Avoid the failure pattern that made the earlier draft hard to read:
    definitions before motivation, abstract noun-heavy prose, repeated
    explanations of the same relationship, full component classes where a
    template fragment suffices, and examples that apply equally to both terms
    they are supposed to distinguish.
- **User-facing text follows the writing guide.** Docs pages, READMEs,
  public docstrings, error messages, and changelog entries follow
  [`docs/best-practices/writing-docs.md`](docs/best-practices/writing-docs.md),
  which also holds the rules for docs examples. Two rules apply even when
  you do not open it:
  - Keep lines in code blocks at 70 characters or fewer when practical. The
    rendered documentation column is narrower than a terminal. This applies
    to fenced code in Markdown and code examples inside docstrings.
  - Use `citry` for complete Python component examples and `citry-html` for
    template-only examples. Use `html` only for plain HTML without Citry or
    Vue syntax. The ordinary HTML lexer marks valid attributes such as
    `@click` as errors.
- **Don't announce the text; write it.** In every kind of text, cut
  words that only say what is coming or that something is being written
  down. A heading names its subject: "Maintainer decisions", not
  "Maintainer decisions recorded here". A section starts with its first
  fact, not with a sentence such as "This section describes how the
  cache works" or "Below is a summary of the changes"; the heading and
  the text that follows already tell the reader what they are reading.
- **Put the main clause first.** Say what happens, then why or when:
  "The site crashed: the server overloaded, and the backup failed to
  start", not "Because the server overloaded and the backup failed to
  start, the site crashed." With more than two conditions, list them
  as bullets under the main clause.
- **Keep bullets short.** A bullet over about 55 words (three lines on
  a wide screen) is hard to scan, above all one that opens with a bold
  title. Turn it into a subheading with paragraphs, or split it into
  shorter paragraphs or a nested list, so the layout separates the
  ideas.
- **Number the headings.** Number a doc's sections and subsections
  ("3. Data flow", "3.1 Withheld by identity") so readers can find and
  cite them. The public docs pages under
  [`docs_site/content/`](docs_site/content/) (the citry.dev site) may
  skip the numbers.
- **No em dashes** (the U+2014 character) in agent docs, code comments, or
  docstrings. Use a hyphen, a comma, parentheses, or two sentences. A
  PostToolUse hook ([`.claude/hooks/check-em-dashes.py`](.claude/hooks/check-em-dashes.py))
  warns when one slips through.
- **Never call an integration mechanism a "seam".** The word is
  placeholder jargon that hides what the thing is; name the concrete
  mechanism instead: the hook, the extension point, the registered
  callback, the public function, the route. This applies to prose,
  comments, identifiers, and file names alike. The same PostToolUse hook
  warns when the word slips through.
- Prefer a robust solution over a one-line shortcut. When choosing between
  proper architecture and a quick patch, recommend the proper one outright.
- Honest analysis. Do not validate user suggestions uncritically.
- **Judge by evidence, and state results with confidence.**
  - Judge a tool, library or design by what you checked: its code, its
    tests, and whether it does the job. A label such as "alpha", "0.x",
    "no releases yet" or "few stars" is one fact among others, not a
    verdict. Report what you found when you read it.
  - When work was done properly, state its result plainly and stand
    behind it. Name the limits once, in their own section, and make them
    specific: what was not measured, and what could change the result.
    Then invite others to check it and try to break it. Do not attach
    "preliminary", "early" or "tentative" to every mention, or hedge
    every sentence. Repeated hedging reads as doubt about the work, not
    as rigour.
  - Caution about an uncertain claim means testing it (Mechanism 6,
    "Prove uncertain behavior"), not softening the wording.
- **Design docs must state error modes, not only the happy path.** When a
  design doc proposes a setting, field, format, or mechanism, say what happens
  on invalid or unexpected input: rejected at construction, ignored, defaulted,
  or degraded. A reader deciding whether to rely on the thing needs its failure
  behavior, and the answer often surfaces a design gap. For a setting, cover at
  least the out-of-range value; for a wire field, the missing, extra, or wrong
  value; for a mechanism, the input it cannot handle.
- Sentence case for markdown headings.
- Don't use `vendor` as a verb. This generalizes further - the way you talk and write
  should be simpler and avoid needless jargon, so that even a newcomer engineer could understand.
- Don't use `falsify` or its other forms (`falsifies`, `falsified`,
  `falsifier`, `falsification`, `falsifiability`) unless no plainer word fits.
  Say what the evidence shows instead: "the measurement rules out one third",
  "this result would show the design is wrong", "the test that would disprove
  X". The word reads as jargon and leaves unclear whether a claim was tested,
  disproved, or only shown to be testable. Existing design docs under
  `docs/design/` keep their wording until a section is next edited; reword the
  section you touch.

## Writing rule - don't document what isn't there

If a field, function, or approach was removed, do not mention it in agent docs
or code comments to "warn" people off it. Doing so re-adds the deprecated token
to the searchable codebase and gives agents a pattern to latch onto. Frame
guardrails positively ("the rule is X") rather than negatively ("the old Y is
gone, don't reintroduce it"). The reflex fires at write-time: when you catch
yourself writing "renamed from", "replaces", "no longer", or "instead of" in a
doc or comment, reframe in terms of what is there now.
(`RATIONALE.md` post-mortems are the narrow exception, and even there prefer
abstract framing of the failure mode.)

## Check every change against the versioning rules

Users pin `citry>=1.0.0,<2` and expect their code to keep working on every
1.x release. So when you write a change to code under `crates/` or
`packages/`, and when you review one, check it against the rules in
[`docs/codebase.md`](docs/codebase.md#breaking-changes) and the Versioning
and support page (`docs_site/content/about/versioning.md`), and say the
result in the pull request.

- **Does it break anything the 1.x promise covers?** The lists in
  [Breaking changes](docs/codebase.md#breaking-changes) say what is
  covered. Adding a name or an optional argument is not a break. A break
  cannot ship in 1.x as written: keep the old behavior and deprecate it
  ([Deprecating a feature](docs/codebase.md#deprecating-a-feature)), or
  hold the change for the next major release. A security fix may refuse
  input Citry used to accept, and its changelog entry says so. For any
  other break, ask the maintainer before opening the pull request.
- **Does one release write data that another release reads?** For example
  an Events request, a State token, a cache entry, or the JSON of
  `citry check`. Follow [Contract versions](docs/codebase.md#contract-versions).
  A public format (one the docs describe, or that tools outside Citry
  read) does not change incompatibly in 1.x: the change gets a new number,
  such as `citry-events/2`, and ships beside the old one until a major
  release drops it. An internal format (one only Citry's own code reads
  back) may get a new version number only when the 1.x releases already
  out treat an unknown version as missing. If you cannot tell which kind
  it is, treat it as public.
- **Which version does the package need next?** A fix needs a patch
  release, a new feature or a deprecation needs a minor release, and a
  removal needs a major release. When the change needs a bigger release
  than the one being prepared, say so in the pull request rather than
  shipping it under the smaller number.

Experimental features and the "not covered" list in Breaking changes may
change in a minor release. The rules cover `citry` and every other package
at 1.0.0 or later; `citry-ui` stays at 0.x, and a `citry-core` change counts
only when it changes a covered `citry` behavior.

The independent reviewer (Mechanism 6) runs the same check and reports what
it found, or that the change touches nothing the rules cover.

## Changelog entries

Each published package owns its `CHANGELOG.md`. The root one belongs only to
the Python `citry` package; every other package keeps one in its own
directory, such as `packages/py/citry_core/CHANGELOG.md` or
`packages/editors/vscode/CHANGELOG.md`. Record each change exactly once, in
the changelog of the package it affects.

Before you finish any change to code under `crates/` or `packages/`, decide
whether it needs an entry. Users read the changelog to decide whether to
upgrade, so the test is: does a user of the package need to know this, or do
anything differently? If not, leave it out; the commit history records it.

- **Add an entry** when the change is observable from outside the package: a
  fix to documented or relied-on behavior, a new or changed public API, a
  behavior or default change, a deprecation, or a performance change a user
  would notice.
- **Skip the entry** for internal refactors, test-only changes,
  CI/tooling/dependency bumps, and docstring/comment edits.
- **When unsure**, phrase the entry as "you can now ..." or "X no longer
  happens when you ..." where *you* is an ordinary user of the package. If
  the only honest *you* is "you, a maintainer", it is not a changelog entry.
  A batch of internal fixes can still earn one high-level line, such as
  "various caching leaks fixed".

Write the entry for that user, not by copying the shape of the entries
around it:

- Lead with the outcome: what users can now do, what behaves differently, or
  what they must change when upgrading.
- Keep one user-visible change to one sentence when practical, grouping the
  related implementation work under it rather than listing every internal
  type, dependency, or edge case.
- Name only the APIs and keywords a reader needs to recognize the feature.
  Exhaustive detail belongs in the commit, issue, or design document.
- Use a small before/after example when it is faster to read than prose, and
  show only the lines that change.
- Give a breaking change enough room for its migration; keep ordinary
  additions and fixes short enough to scan.

## Pointers

- Operating rules -> this file
- Cross-crate architecture -> [`docs/agent/INDEX.md`](docs/agent/INDEX.md)
- Why the rules exist -> [`docs/agent/RATIONALE.md`](docs/agent/RATIONALE.md)
- Monorepo dev / build / release -> [`docs/codebase.md`](docs/codebase.md)
- Writing user-facing text ->
  [`docs/best-practices/writing-docs.md`](docs/best-practices/writing-docs.md)
- Brand assets (the C3 logo, favicons, icons) ->
  [`docs/codebase.md`](docs/codebase.md) "Brand assets"
- Python `citry` changelog -> [`CHANGELOG.md`](CHANGELOG.md); auxiliary package
  changelogs live with their packages

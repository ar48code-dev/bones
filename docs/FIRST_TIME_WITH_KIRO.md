# First time with Kiro: the process for this project
Verified in Kiro's docs: open a folder (File > Open Folder, drag and drop, or `kiro .`); steering files live in `.kiro/steering/` and are shared across Kiro surfaces; specs have three phases (requirements, design, tasks) with a Spec mode (approval gates) and a Quick Spec mode (no gates); the model, agent and reasoning effort are picked in the chat input; checkpoints and rewind can undo agent changes. Menu names can differ in your version, so trust what you see on screen over this file.

## Before opening Kiro
1. Unzip `bones-kiro-package.zip`. This one folder is everything. The separate .md files you were given are copies of files already inside it.
2. Put your name in `LICENSE`. Install Python 3.11+. In a terminal inside the folder: `python -m venv .venv`, activate it, `pip install -r requirements.txt`.
3. `git init`, then commit everything with the message "seed: disclosed pre-existing work". This dated commit is your evidence of what existed at the start.

## Open and check
4. Open the folder in Kiro and trust the workspace. In the Kiro (ghost) panel confirm: Steering lists product, tech, structure, honesty; Specs lists bones-runtime, orbit-app, second-chance-app, proof-playground. Do NOT click "Generate steering docs": yours already exist.
5. If you see Supervised and Autopilot modes, start in Supervised so you approve each change.

## First conversation (do not skip)
6. Pick a model (see below), open a new chat, and paste `docs/KIRO_MASTER_PROMPT.md`. Add this line at the end: "Do not write any code yet. First tell me what you understood, the build order, and any gaps or contradictions you found in the steering and specs."
7. Read the answer. Fix misunderstandings in the spec files before any coding.

## Then, per task
8. Open `.kiro/specs/bones-runtime/tasks.md`. If Kiro shows Start buttons beside tasks, use them. If not, say in chat: "Execute task T0 from .kiro/specs/bones-runtime/tasks.md". (I could not verify that Kiro recognizes hand-written specs, so test with T0.)
9. After each task: read the diff, run `make test`, commit with a message naming the task, and let Kiro append to `docs/BUILD_LOG.md`.
10. If a change goes wrong, use Kiro's checkpoint/rewind or `git checkout`. Do not keep a broken state.
11. Create hooks (`docs/KIRO_HOOKS.md`): the shell guard and secret scan first; the test-running hooks after tests exist; the Stop hook any time.
12. Enable the MCP server only after spec task T16 is done.

## Models (what you pick in the chat input)
- Auto: Kiro chooses per task; fine for routine edits.
- Sonnet: the workhorse for most task execution and UI work.
- Opus: use for spec review, hard design (journal, crash recovery), and debugging failing property tests.
- Fable (if your picker shows it): the highest tier Anthropic lists; use sparingly for deep audits.
- Raise reasoning effort for hard tasks. Each model shows a credit multiplier in the picker; read it.
- Record which model you used for which kind of task in `docs/BUILD_LOG.md` (it is part of your Kiro write-up).
The specs and property tests are your safety net with any model.

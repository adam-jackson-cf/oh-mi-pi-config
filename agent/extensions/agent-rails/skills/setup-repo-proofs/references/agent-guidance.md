# Agent guidance

## Objective

Install the structure guidance skill: a repo-local agent skill holding the structure and naming judgment no check can make,
filled with the target's facts. Its index is the skill's `SKILL.md`.

## Guidance

- **Scope.** The skill covers placement, naming, versions and restructuring of code, folders and modules.
  Test placement, test tiers and test writing are outside it, and the installed text says so.
  No `proofs.toml` claim lists it as a control, and it never counts as enforcement ([design principles](design-principles.md), principle 6).
- **Tiers.** Full installs it and Minimal omits it; the owner can add it to Minimal or drop it from Full at Step 5.
  On a rerun, a tier that omits it leaves an earlier install, its pointer and its link in place, changed only as Step 6 action 6 requires.
- **Checked paths.** A tier that installs it has agent skills: Step 2 maps `SKILL.metadata` as applicable for that tier, never
  as an `absent` exclusion, and the structure checks' path map holds the index folder as an agent-skill root (the tooling pack's
  `agent_skill_layout`) and, when written, the `.claude/skills/` folder as agent-skill links. A tier that omits it keeps the Step 1 evidence.
  Unless the repository defines one (a schema file, or the frontmatter shape its existing skills share), the `SKILL.metadata`
  target schema is the template's frontmatter: quoted `name` and `description` strings, `name` equal to the skill folder name,
  `description` starting "Use when" in any case; no schema file is written.
- **Homes.** The index's location is the first that applies:
  1. a location an instruction file tracked in the repository names for agent skills;
  2. the folder holding the repository's existing agent skills;
  3. else `.agents/skills/<skill_name>/SKILL.md`.

  An earlier install (the skill a bullet rendered from `assets/templates/agents/root-section.md` names, under any heading)
  is refreshed at its own path, keeping its name and its `Repository decisions` bullets.
- **Pointer.** The root instruction file is `AGENTS.md` when it exists, else a root `CLAUDE.md`, else a new `AGENTS.md`;
  write the file a symlink resolves to, never the symlink. Render `assets/templates/agents/root-section.md` into it:
  when it has a section whose heading names structure, layout or architecture, add only the bullet, as that section's last;
  otherwise append the section at the end of the file. A file that already points to the skill gets nothing.
- **Link.** When the repository has a `CLAUDE.md` or a `.claude/` folder, `.claude/skills/<skill_name>` is a relative symlink
  to the folder holding the index, unless the index already lives there or a link on its path already reaches that folder.
- **Text.** Copy `assets/templates/installed/SKILL.md` verbatim outside its placeholders; the `Precedence` bullet settles any
  conflict with an instruction file. The template holds no rule a check enforces; those reach the skill only through `Precedence`.
  An owner decision about the text never edits a template bullet; it becomes a `Repository decisions` bullet in the owner's words.
  Only instruction files and the installed skill change; human documentation is never edited.
- **Notes.** Compare each template bullet with every instruction file and agent skill tracked in the repository (never the skill being
  refreshed) and list each bullet one contradicts or already states, with its `path:line`. Show the list at Step 5 beside
  the skill's row as notes, never as questions, and in the result's Verification section as follow-ups for the owner;
  nothing is written for them.
- **Placeholders** take one value each from the Step 1 inventory and Step 2 mapping, describing the repository as Step 6 leaves it.
  A fact with no evidence drops its line; never write that something is absent.
  - `skill_name`: `code-structure`, or an earlier install's name. `index_path`: the index path from the repository root.
    `repo_name`: the remote URL's last path segment without `.git`, else the Git root folder name.
  - `check_command`: the check entrypoint command ([gate wiring](gate-wiring.md)).
  - `layout_config`: each config path holding the tier or owner maps the structure checks read, comma-separated; never a copy of the maps.
  - `entry_points`: each CLI, API or app entry point path. `runtime_data`: each root folder holding data operators or users edit,
    then each package folder holding data its package loads at run time, as `<path> (operator)` or `<path> (package)`.
  - `glossary`: the glossary path an instruction file names.
  - `repository_decisions`: each `Repository decisions` bullet of an earlier install, unchanged unless a Step 5 decision in
    this run replaces or withdraws it, then each other owner decision Step 5 recorded about this skill's text that no kept
    bullet already states (re-confirming a kept bullet changes nothing); with none, remove the whole section: its heading, its
    lead sentence and this placeholder line.
- **Rendering checks.** No `{{` remains and the frontmatter parses; the pointer resolves to the index, and the link to the index folder;
  `Repository decisions` appears only as its own section's heading, and only when that section holds a bullet.

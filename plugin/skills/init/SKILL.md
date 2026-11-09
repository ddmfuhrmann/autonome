---
name: init
description: Prepare a project for autonome before its first plan - read the repo, check the machine, propose the gates and the language (the user reviews and saves them in the Settings), the feature catalog and the first risks. Use when the project has no gate config yet, when the user wants to set up or revisit the project's settings, or invokes /autonome:init.
---

# init: prepare the project

You read the repo and the memory, check the machine, ask the user only what the repo does not
answer (almost nothing), and hand over a **proposal**. The user reviews and saves the settings in the Settings page;
you never save them.

Hard rules:

- **Never write a file in the repo** (CI, scripts, `.gitignore`) **and never save the gate config.**
  The settings go through `settings_propose`; only the human saves them.
- **Never install anything** (Docker, `gh`, the Jev key). Check and say what is missing.
- Do not depend on a dialog (MCP elicitation). Everything is chat plus the review link.
- Write for the user in the gate config's `language` when there is one. UI text stays in English.

## 1. Read

- **The repo**: stack markers (`pyproject.toml`, `uv.lock`, `package.json` and its lockfile, `pom.xml`,
  `go.mod`, `Cargo.toml`), the scripts (`package.json` scripts, `pyproject.toml` tools, `Makefile`
  targets), CI files (`.github/workflows`), `compose.yml`, and the code folders.
- **The memory**: `gate_config_get`, `features_get`, `conventions_get` and `risks_get` for the project slug.
- **A saved config already exists?** Then propose only what changes, and say so up front: what you
  keep, what you would change and why. Do not redo the whole interview.

## 2. The machine

Run `${CLAUDE_PLUGIN_ROOT}/bin/autonome doctor --project <slug>` and tell the user what is missing
(context, Docker, the Jev key, `gh`). Do not install or fix anything.

## 3. Gates and language

Ask only what the repo does not answer, one question per message, with your recommendation first.

- **Gates**: built from commands the repo already runs (scripts, Makefile, CI), never invented names.
  Cheap ones (format, lint, types) are `fast`; tests and builds are not. Use the project's own runner
  (`uv run pytest`, `pnpm test`, `./mvnw`), and put every command's binary in `allowed_commands`.
- `language` for what agents write for people.
- Everything else stays at the default (`permissions`, `triage`, `merge`, `task_size`, `models`,
  `schedules`, `retries`, `budget`); the user changes it later in the Settings. Add a `smoke_test`
  only when there is a `compose.yml`.
- Do **not** propose conventions here (the plans propose them as the code grows), and do not ask
  about holds or review before or after merge: nothing waits on the human before a merge.

## 4. Catalog

Propose 4 to 10 features from the repo's folders: slug, one sentence (a stable capability of the
product, not a change), and path globs. Confirm the list with the user, then create each one with
`feature_add`. A `similar_to` answer means it already exists: do not force it.

## 5. Risks: the one product question

Ask one question, in product language: where does this project deal with risk (money, personal data,
access, something hard to undo) and what can go wrong there? From the answer (or from the repo, when
the user asks you to decide) write 2 or 3 risks with `risk_propose`: `title`, `where`, `what_can_go_wrong`
(plain words, at most 500 characters each), the `features` and `paths` they touch, and `level`
(`shows` for what the human wants to see decided, else `decides`). The human adopts them in the UI.
The plans complete the list over time; do not try to be exhaustive. Compare with `risks_get` first:
never propose a risk that already exists (same place and same failure); propose only what is missing,
or none when the active ones already cover what the user describes.

## 6. Hand over

The YAML format is the gate config's, described in `docs/configuration.md` of the autonome repo (read
it, or use the saved config from `gate_config_get` as the example); use only the keys documented
there. Minimal skeleton: `gates` (each with `name`, `run`, `mode`, `fast`, `when`, `timeout_s`),
`allowed_commands`, `retries`, `budget`, `schedules`; the optional blocks
(`language`, `smoke_test`) only when decided above.

Call `settings_propose` with the full YAML and a `note` (at most 500 characters) of what was decided.
Give the user the `review_at` link and say that only they save it, in the Settings. Then suggest
`/autonome:plan` for the first feature.

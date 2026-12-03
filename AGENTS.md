# DeepArk agent instructions

## Team scope

Read `README.md`, `CONTRIBUTING.md`, `docs/OPERATIONS.md`, and `docs/TESTING.md` before work. Developers may choose their checkout paths. Use a separate checkout or worktree for concurrent tasks and preserve other developers' directories.

If `AGENTS.local.md` exists at the repository root, read it for developer-specific setup. Keep personal checkout notes and the restricted operations record entry point there. The team rules apply to all checkouts.

## Code and verification

- `plugins/deepark_companion/` is the maintained companion source. Preserve the current AstrBot integration unless the task requires changing it.
- Run relevant tests; baseline offline command: `python3 -m unittest discover -s tests/unit -v` from the repository root.
- Never glob-execute scripts: scripts/evaluation/ calls live providers; scripts/maintenance/ can mutate production. SDK tests live in tests/integration/.
- Record the tested commit and actual command/results. Historical test reports are not fresh verification. New plugins belong in plugins/<plugin_name>/ with their own metadata and config schema.
- `reference/` and `dafeiyu-config-pack/` are optional local references, not required dependencies.

## Production

- Obtain production connection details and deployment paths from the restricted operations record. Follow the shared runbook to load this checkout’s ignored `.env.local` for `PRODUCTION_SSH_HOST`.
- Routine development does not authorize deployment, configuration changes, restart, or live message sends. Follow the current task's explicit scope and existing session authorization.
- No separate test QQ is planned. Use synthetic inputs, fake sends and temporary storage. Use isolated tests without a production OneBot connection or a second QQ login.
- Never print credentials or copy production credentials/chat databases into the repository or onto a developer's computer.
- Coordinate one production operator at a time. Back up affected state before authorized changes; keep code/config rollback separate from database restoration.
- Do not blindly rerun historical deploy/activate/rollback scripts. Inspect their fixed paths, assumptions and side effects first.

## Documentation

Update implemented behavior in [feature docs](docs/features/) and current production facts in [operations](docs/OPERATIONS.md). Record completed releases in the [release log](docs/history/RELEASES.md). Mark proposal status in design docs. Historical records, including `docs/history/GOAL.md`, describe previous work. Use the current task's authorization for new work.

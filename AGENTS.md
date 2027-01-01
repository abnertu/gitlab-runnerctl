# AGENTS Instructions

gitlab-runnerctl is a command that sets up GitLab Runner instances on an Arch Linux or NixOS host. The operator of the host runs it as root. Each instance runs as its own system account in its own rootless Podman.

## Scope

- Build only the parts that the user named. A part is a command, an option, a package, a tool or a guide.
- Write each part that a review finding or your own idea asks for as a question to the user. Do not build it. A project otherwise grows beyond its purpose.

## Runtime contracts

- `register` takes the token only through `GITLAB_RUNNER_TOKEN`.
- `remove` passes the stored token to curl only on stdin.
- Use only the lock `/run/lock/runnerctl.lock`, with the label `Runner operation`. Never share a lock with another tool.
- Keep each instance on its own account, with `concurrent = 1`.
- On the `nixos` platform, the NixOS configuration owns the account, its sub-ID ranges and linger. runnerctl only checks them.
- On the `nixos` platform, the stop of `gitlab-runnerctl-instance-<name>.service` withdraws the instance. Keep its name stable, because a rename withdraws and restarts each Runner once.
- Write the pending marker before the first trust, configuration, unit, image or service change of a `reconcile`. Account, sub-ID and user-manager preparation come before it, and they are idempotent.
- Clear the marker only after the service runs as declared.
- `reconcile`, `purge`, `remove`, `register`, `verify`, `prune-images` and `prune-volumes` change live host state. Get the user's go-ahead before you run them on a real host.

## Secrets

- Never read or print Runner tokens.
- Keep them out of Git, command arguments, logs and error messages.
- Keep them out of the progress output too.
- Use fake values in tests and fixtures.

## Git

- Write commits in [Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/) format.
- Start the type, the scope and the description in lowercase. Keep the case of code identifiers and proper nouns.
- For a non-trivial change, write a commit body that explains why.
- Mark a breaking change with `!` and a `BREAKING CHANGE:` footer.
- Author commits as the user alone. Add no agent trailers or links, such as `Co-Authored-By` or a session URL.
- Commit as the plan progresses.
- Before you push, squash related commits into one commit to keep the history clean.
- Push only after the user approves that push. A push is public and starts pipelines.

## Releases

- Version releases with [Semantic Versioning 2.0.0](https://semver.org/).
- Name each release tag with the bare version, such as `1.2.3`. If the repo already uses a tag prefix, such as `v`, keep it.
- `pyproject.toml` holds the only version literal.
- Use `just release X.Y.Z` to set the version, prepend git-cliff notes, commit and tag locally.
- Raise the version when a plan is complete or when a change is breaking. The version, the changelog and the tag go on without a release.
- Start `Publish Release` only when the user asks for a release: `gh workflow run publish-release.yml -f tag=vX.Y.Z`. A pushed tag alone publishes nothing.
- Push the branch and its tag together with `git push --atomic`. `Publish Release` validates the tagged commit itself, so the tag needs no earlier pipeline.
- Never move a pushed tag. If the release workflow fails, fix it on `main` and run it again with `workflow_dispatch`.

## Tests

- Add a test to the repo only when it guards behavior that no existing test covers.
- The test must fail when that behavior breaks. Weigh this before you add each test. A test that cannot fail hides the break that it claims to guard.
- Run throwaway tests freely to check your work.
- Keep throwaway tests out of the repo unless they meet the bar above.
- Never let a test reach a real native command. Patch the functions of `runnerctl.operations` that run one. A stub on `PATH` does not work, because `PLATFORMS` holds absolute paths.

## Validation

- Load the `code-quality` skill before you change code.
- Prove a result on the program that the user runs, in its version. A test with another copy can pass while the program of the user fails.
- Validate with `nix flake check`. It runs the unit tests, pyright, the module test, and the formatter and linter of each language.
- Format the files with `nix fmt`. It also applies the safe lint fixes.
- Run `just docs` after you change a module option, a command of `cli.py` or a key of `SCHEMA` in `config.py`. It writes `docs/reference/`, and `nix flake check` fails while that directory is stale.
- Flakes see tracked files only. Stage each new file with `git add` before a Nix command.

## CI

- Keep a CI check only when it catches a concrete failure that no existing check covers.
- Identify that failure before you add or keep the check.
- Apply the test rules to CI checks too.
- Run the repo's entry points against real inputs or isolated fixtures.
- Reject duplicate checks, source-text assertions, copied inventories and checks that only prove that a command or file exists. Such a check adds run time and catches no failure.
- Propagate command failures.
- Count a missing prerequisite or skipped required coverage as a failure. A skipped check otherwise reports success.
- After you change these rules, audit the repo against them.
- Validate changes locally. Then verify the required CI on the pushed commit. The CI environment differs from the local one.
- Set a time limit for each job, such as `timeout-minutes` or `timeout`. A hung job otherwise holds a runner until the host limit.
- Report each uncovered contract and each unavailable check.
- Name CI files in kebab-case by purpose, such as `deploy-production.yml`.
- Keep reserved host filenames, including `.gitlab-ci.yml`.
- Name workflows in Title Case, such as `Deploy Production`.
- Keep the repository name out of workflow names.
- Name the workflow that validates the whole repository by its action alone, such as `Validate`.
- Name job IDs in snake_case, such as `build_image`.
- Preserve proper nouns and code identifiers when applying case.
- Prefer a specific purpose, such as `deploy-production.yml`, over a vague name, such as `production.yml`.
- Omit redundant host or artifact words, as in `github-action-build.yml` and `build-workflow.yml`.
- Name each workflow, job and step by its target and action.
- Keep job display names unique within the repository. Required checks select a job by its name.
- Update dispatch references, dependencies, release gates, required check contexts and badges together when renaming CI artifacts.
- Start each release job with a check that the tagged commit is on the default branch. A tag can point at a commit that no branch pipeline checked.
- Match release jobs to the tag format of the version, such as `/^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$/`.
- A tag pipeline uses the CI config of the tagged commit. Merge a CI change to the default branch before you tag.
- Run the checks in a workflow on `pull_request` and on `push` to branches.
- In a workflow with a `paths` filter, include each local action and each reusable workflow that the workflow uses. A change to one of them then starts the workflow.
- Start each GitHub step name with a verb, such as `Install Dependencies` or `Run Tests`.
- Run the release in a separate workflow.
- Check out release jobs with `fetch-depth: 0`, so that the ancestry check sees the default branch.

## Docs

- Keep each doc concise and plain. Each sentence must carry information.
- Write only general rules in `AGENTS.md`. A general rule changes how an agent does later, unrelated tasks.
- Record a fact about one place or one failure at its source: a code comment, a test, a commit body, an ADR or an issue.
- Generate a reference for options, commands and an API from the code. Write Markdown by hand only for content that no declaration holds. A hand-copied table goes stale.
- Give the reason of a rule in the same list item, when an agent cannot derive it. The reason decides the cases that the rule does not name.
- Start a section of rules with a lead paragraph only when its rules share one reason or one principle. State it in one to three descriptions.
- Write no instruction in a lead. Write each rule as a list item, one rule for each item.
- A lead must decide a case that no item names. Delete a lead for which you can name no such case.
- State only what a reader can check in the code, a test, a measurement or a source. Describe a planned feature as planned.
- Leave out praise words, such as `powerful` or `seamless`. Use `all`, `each` and `never` in a claim only when the code enforces it.
- Use the word that a developer with English as a second language knows. Explain a term of the project once, at its first use.
- Write English docs in US English. Follow these rules of [ASD-STE100](https://www.asd-ste100.org/), but not its dictionary:
  - Give one instruction in each sentence.
  - Write instructions in the imperative and in the active voice.
  - Use one word for one meaning, and one meaning for one word.
  - An instruction has 20 words or fewer. A description has 25 words or fewer.
- Review each sentence over these limits. Split it if it holds more than one instruction or fact.
- Use a numbered list for three or more instructions in a fixed order, also across sentences.
- Write a set of full-sentence items, or of more than five items, as a bullet list. Otherwise, the set can stay in one sentence, even when the sentence is over the limits.
- Write a non-English doc in two passes:
  1. Write an English draft to these rules.
  2. Translate the draft:
     1. Keep its sentence boundaries and one term for each concept.
     2. Keep commands, paths and code unchanged.
     3. Use the natural word order of the target language.
- Read the guide of a feature in `docs/` before you change that feature.
- Read [docs/assets/demo/README.md](docs/assets/demo/README.md) before you change or record the demo.

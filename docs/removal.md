# Removal

`purge` stops an instance and keeps its account and data. `remove` deletes the instance completely.

## Purge

Run `purge <instance>` to stop declared services and retire their matching public policy.
It removes the user unit, enablement links, registration template and declared CA copies.
It retains accounts, subordinate allocations, images, cache, volumes and the complete runtime configuration.

Stopping the active service can remove its disposable manager through the existing unit commands.
Purge also stops a unit that waits to restart after its manager exited.
It refuses that unit while the manager container still runs, or when the unit restarts first. Then run purge again.
It refuses a unit that runs a start or stop command.
Stopped containers and unrelated containers remain untouched.

Purge refuses foreign ownership, policy drift, unsupported unit overrides and a running orphan manager.
It needs the existing user bus, Podman 4.8 or later, and initialized default overlay storage with SQLite.
The default engine runtime and its current-boot readiness marker must already exist.
Retirement queries use fixed storage and runtime paths with packaged engine settings.
Purge does not support custom storage layouts.
It does not prepare missing prerequisites.

A `.purge.pending` marker records retirement progress and the original public policy digest.
Retry failed retirement with the original declaration and required prerequisites.
Keep the original public CA source available until retirement completes.
Reconciliation refuses unfinished retirement.
Preflight and plan report its marker without changing it.
Purge preserves existing `.reconcile.pending` and `.trust.pending` markers.
A repeated purge checks the retired runtime state and reports `unchanged`.

## Remove

Run `remove <instance>` to preview the complete removal of an instance.
The preview lists each removal item, changes nothing and exits with status 1.
Run `remove <instance> --yes` to remove the instance.
It prints `<instance>: removed`, or `<instance>: unchanged` when nothing remains.
Removal does these steps in order:

1. It disables linger, stops the user manager and terminates the sessions of the account.
2. It kills every process of the Runner UID and its sub-UID range, including running containers.
3. It deletes the runner in GitLab, and then deletes `config.toml`.
4. It removes the declared CA copies and refreshes host trust.
5. It removes both subordinate allocations.
6. It deletes the account, the linger file, the group and the home.

Step 2 sends SIGTERM first, and SIGKILL after about 15 seconds.
Removal fails when a process remains after about 30 seconds.
A zombie process remains until its parent reaps it. The error names each zombie and its parent PID.
A retry without the account does step 2 again before the GitLab deletion.
Removal also completes for a partly provisioned instance, without a user bus, runtime configuration or Podman storage.

Removal refuses these conditions before any change:

- a foreign owner of the account name, the UID, the group or the home;
- an account home that differs from the declaration;
- a drifted or overlapping subordinate allocation;
- a mount at or under the home;
- a missing host executable for a step that must run;
- an invalid registration, unless you pass `--keep-gitlab`.

The stored token reaches curl only on stdin.
A GitLab deletion failure stops removal before any CA, sub-ID, account or home change.
The token then stays in `config.toml`.
`--keep-gitlab` skips the GitLab deletion.
Use it only after you confirm that the runner is gone in GitLab.

Delete the instance declaration after removal.
A later `reconcile` of a declared instance creates the account again.

## Recover from an interrupted removal

Each step is idempotent. After a failure, correct the cause. Then run `remove <instance> --yes` again.

### GitLab rejects the token

Removal can stop after GitLab deletes the runner and before `config.toml` is gone.
The retry then sends the deleted token, and GitLab rejects it.

1. Confirm that the runner is gone in GitLab.
2. Run `remove <instance> --yes --keep-gitlab`.

### Host trust is stale

Removal can also stop after it removes a CA copy and before the trust refresh.
Before it removes a copy, it writes `.trust.pending` if the Runner UID owns the instance config directory.
While other instance state remains, the retry refreshes trust in each of these cases:

- a CA copy remains;
- the trust marker remains;
- the declaration names the CA.

A retry that prints `unchanged` does no refresh.

1. Check that the instance config directory exists and that the Runner UID owns it.
2. If either check fails, run `trust extract-compat` by hand.

### A group remains

With the account gone, removal deletes a leftover group only when its GID equals the declared UID.
It refuses another leftover group, and a group with members.

1. Inspect that group.
2. Run `groupdel` by hand.

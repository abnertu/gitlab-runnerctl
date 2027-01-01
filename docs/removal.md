# Removal

`purge` stops an instance and keeps its account and data. `remove` also deletes the data and the runner in GitLab.
On Arch, `remove` deletes the account too.

## Purge

Run `purge <instance>` to stop the instance and remove the files that `reconcile` wrote for it:
the user unit with its links, the registration template and the CA copies.
It also removes the [registry certificate directory](#registry-certificate-directory) when the rule allows it.
It stops the service and the Podman socket together, so the manager reports a running job to GitLab as failed.
It removes each container of a job, running or exited, after the manager stopped.
It finds them by the label `com.gitlab.gitlab-runner.managed=true`, which GitLab Runner sets. The cache volumes stay.
If the removal of a job container fails, `purge` fails and keeps its marker. Remove the container as the Runner account with `podman rm --force`.
Then run `purge` again. `remove` deletes the instance without this step.
It keeps the account, the sub-ID ranges, the images, the volumes and `config.toml` with the registration.

`purge` also stops a unit that waits to restart after its manager exited.
It refuses that unit while the manager container still runs, or when the unit restarts first. Then run `purge` again.
It refuses a unit that runs a start or stop command.
A container without the label stays.

`purge` refuses these conditions:

- a file of another owner;
- a managed file that differs from the declaration;
- a drop-in or an alias of the user unit;
- a manager container that runs without its unit.

`purge` needs these parts of the host, and it does not prepare a missing one:

- the user bus of the account;
- Podman 4.8 or later, started at least once since the boot;
- the default overlay storage of Podman with its SQLite database. A custom storage location is not supported.

A `.purge.pending` marker records the progress of `purge` and a digest of the declared files.
After a failure, correct the cause. Then run `purge` again with the same declaration and the same CA file.
Until `purge` ends, `reconcile` refuses the instance. `preflight` and `plan` report the marker.
`purge` keeps the markers `.reconcile.pending` and `.trust.pending`.
A second `purge` prints `unchanged`.

## Remove

Run `remove <instance>` to preview the removal of an instance. The preview changes nothing and ends with status 1:

```console
$ sudo runnerctl -c frontend.toml remove frontend
- stop the user manager and kill every process of UID 1001 and its sub-UID range 165536:65536, including running containers
- remove CA copy /etc/ca-certificates/trust-source/anchors/runnerctl-gitlab-runner-frontend.crt
- remove CA copy /etc/containers/certs.d/gitlab.demo.test/runnerctl-gitlab-runner-frontend.crt
- remove registry certificate directory /etc/containers/certs.d/gitlab.demo.test
- refresh host trust
- remove sub-ID allocation /etc/subuid 165536:65536
- remove sub-ID allocation /etc/subgid 165536:65536
- remove linger /var/lib/systemd/linger/gitlab-runner-frontend
- delete account gitlab-runner-frontend
- delete group gitlab-runner-frontend
- delete home /home/gitlab-runner-frontend
rerun with --yes to remove frontend
```

This instance has no registration. With one, the preview also lists the runner in GitLab.
It lists `remove registry certificate directory <path>` only when removal will remove that directory.
Run `remove <instance> --yes` to remove the instance.
It prints `<instance>: removed`, or `<instance>: unchanged` when nothing remains.
Removal does these steps in order:

1. It disables linger, stops the user manager and terminates the sessions of the account.
2. It kills every process of the Runner UID and its sub-UID range, including running containers.
3. It deletes the runner in GitLab, and then deletes `config.toml`.
4. It removes the declared CA copies and the registry certificate directory, and refreshes host trust.
5. It removes the sub-ID ranges.
6. It deletes the account, the linger file, the group and the home.

Step 2 sends SIGTERM first, and SIGKILL after about 15 seconds.
Removal fails when a process remains after about 30 seconds.
A zombie process remains until its parent reaps it. The error names each zombie and its parent PID.
A retry without the account does step 2 again before the GitLab deletion.
Removal also works for an instance that `reconcile` set up only in part.

Removal refuses these conditions before any change:

- another owner of the account name, the UID, the group or the home;
- an account home that differs from the declaration;
- a sub-ID range that differs from the declaration or overlaps another range;
- a mount at or under the home;
- a missing host executable for a step that must run;
- an invalid registration, unless you pass `--keep-gitlab`.

The stored token reaches curl only on stdin.
A GitLab deletion failure stops removal before any CA, sub-ID, account or home change.
The token then stays in `config.toml`.
`--keep-gitlab` skips the GitLab deletion.
Use it only after you confirm that the runner is gone in GitLab.

Drop the instance declaration after removal.
A later `reconcile` of a declared instance creates the account again.

On NixOS, the NixOS configuration owns the account, its group, its sub-ID ranges and linger.
There, `remove` keeps them.
It does not need `userdel` or `groupdel`.
It does steps 1–3 without the linger change.
Then it deletes the home.
It makes no refusal about the group.
[NixOS](nixos.md#remove-an-instance) gives the order of the removal and the declaration drop.

## Registry certificate directory

A declared CA puts a copy in `<containerCertsDirectory>/<GitLab host>/`, the registry certificate directory.
When `reconcile` creates that directory, it adds the record file `.runnerctl-created`.
Podman reads only `*.crt`, `*.cert` and `*.key` files there, so it ignores the record.
runnerctl removes the directory only when it created it and only its record remains.
`reconcile` applies this rule without the CA and for an [old GitLab host](#old-gitlab-host).
`purge` and `remove` also apply it.
`plan` lists the removal.

The directory stays in these cases:

- it existed before `reconcile`;
- it holds an operator file;
- it holds the CA copy of another instance with the same GitLab host;
- it holds a `.host-engine-<hex>` temporary file;
- its staging directory holds other content.

Another program that uses host-engine can be writing such a temporary file, so runnerctl never removes it.
The preview, `plan` and the removal error name the file that keeps the directory.
`remove` then fails with `Runner removal left registry certificate directory <path>`.
To recover:

1. Make sure that no runnerctl run and no other host-engine run is active.
2. Delete the temporary file that the message names.
3. Run the command again.

A directory without a record stays, as from runnerctl 0.4.5 or earlier.
An interruption of runnerctl 0.10.2 or earlier can also leave an empty one.
Remove an empty one once with `rmdir /etc/containers/certs.d/<host>`.

`reconcile` prepares the directory as `<containerCertsDirectory>/.runnerctl-staging-<GitLab host>`.
Then it renames it into place, and refuses when the target already exists.
To remove the directory, runnerctl first renames it to that staging name. Then it deletes the record and the directory.
So the next run finds an interrupted directory by its record or its name.
Only runnerctl writes there, under its lock.
The next `reconcile` reuses a staging directory that holds at most the record and `.host-engine-<hex>` temporary files.
It deletes those temporary files.
When the directory is no longer needed, runnerctl removes such a staging directory.
When `reconcile` must create the directory, it refuses a staging directory with other content.
It then fails with `unexpected registry certificate staging directory`.
When the directory is no longer needed, runnerctl keeps it instead.
`plan` and `reconcile` show `keep registry certificate directory <path>: staging directory <path> blocks its removal`.
`remove` fails with the same reason. To recover:

1. Inspect the staging directory.
2. Move the other files out of it.
3. Run `reconcile` again.

On a kernel or file system without `renameat2` and `RENAME_NOREPLACE`, runnerctl refuses to create or remove the directory.
It then fails with `cannot create registry certificate directory without renameat2 and RENAME_NOREPLACE: <path>`.
For a removal, the message starts with `cannot remove`.
A failed removal writes the record again and renames the directory back.
If that write also fails, the error says `it is now <staging path>`. Correct the cause, and run the command again.

### Directory of an operator

runnerctl uses an existing directory with owner `0:0` and mode `0755`, and never removes it.
It never changes the owner or the mode of an existing directory.
With a declared CA, `preflight`, `plan`, `reconcile` and `purge` refuse other metadata before any change.
The message gives the path, the owner and the mode. Do one of these two procedures:

- Set the metadata by hand with `chown 0:0 <path>` and `chmod 0755 <path>`.
- Remove the directory.

## Old GitLab host

A declaration can change its GitLab host. The next `reconcile` then removes the CA copies of the old host.
It finds each old host by the file `<containerCertsDirectory>/<old host>/runnerctl-<service>.crt`.
Without a declared CA, it treats the declared host in the same way.
For each old host, it removes these items in order:

1. `config/certs/<old host>.crt` in the `gitlab-runner` directory of the account.
2. `<containerCertsDirectory>/<old host>/runnerctl-<service>.crt`.
3. The registry certificate directory, when the [rule](#registry-certificate-directory) allows it.

It also removes each registry certificate directory that holds only the record, and each staging directory of its own.
Such a directory is the rest of an interrupted run, also of another instance.
The next `reconcile` of that instance creates its directory again when it needs one.
This cleanup alone prints `<instance>: changed`, but it does not restart the Runner.

After an interruption, the next `reconcile` removes the remaining items.
When the directory stays, the output names it.

A file `config/certs/<host>.crt` without its registry copy belongs to the operator, and it stays.
runnerctl keeps both copies when their contents differ, or when one has another owner or is no regular file.
The output then names both files. Remove by hand each one that no program needs.

`plan` compares the same files and lists the same removals and `keep` lines.

`purge` also leaves a `config/certs/<host>.crt` without its registry copy, unless it has the declared content.

`purge` and `remove` find only the declared host.
Run `reconcile` after a host change, before you run one of them.

## Recover from an interrupted removal

A step that runs again does no harm. After a failure, correct the cause. Then run `remove <instance> --yes` again.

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
A leftover registry certificate directory alone needs no refresh and no host executable.

1. Check that the instance config directory exists and that the Runner UID owns it.
2. If either check fails, run `trust extract-compat` by hand.

### A group remains

With the account gone, removal deletes a leftover group only when its GID equals the declared UID.
It refuses another leftover group, and a group with members.

1. Inspect that group.
2. Run `groupdel` by hand.

# Diagnostics

## Verbose output

Use `--verbose` before the command to show public native diagnostics on stderr:

```bash
sudo runnerctl -c frontend.toml --verbose reconcile frontend
```

A failure of a public command retains both streams, including partial timeout output.
Diagnostics omit command arguments.
They redact authentication tokens, proxy values and URI credentials.
The output of registration, Runner verification and unrestricted runtime inspection stays suppressed in both modes.
Health probes discard HTTP response bodies and ignore the curl startup configuration.

## Colors

Text plans and validation results use colors on a terminal.
Each of these conditions disables the colors:

- redirected output;
- `NO_COLOR` in the environment;
- `TERM=dumb`;
- a non-empty `CI`.

## JSON plans

`plan <instance> --json` prints one list of `{kind, text}` observations on stdout, without colors.
[Operation](operation.md#plan) explains each kind.

## Errors

A failed operation prints one line that starts with `runnerctl:` on stderr, and exits with status 1.
A timeout prints `runnerctl: operation timed out; rerun the selected operation`.
The removal preview also exits with status 1. It is not an error.

## Tokens

- `register` takes the token only from `GITLAB_RUNNER_TOKEN`.
- `remove` passes the stored token to curl only on stdin.
- No token goes into arguments, logs, progress output or error messages.
